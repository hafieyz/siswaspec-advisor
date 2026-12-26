# siswaspec-advisor

"SiswaSpecs AI": the AI laptop advisor behind the SiswaSpecs site. A student
says their course and budget, and the advisor recommends the top 3 laptops on
sale within that budget that can actually run their course software.

Spec: `docs/specs/ai-advisor.md` in `hafieyz/siswaspec`.

## How it works

```
site (vanilla JS)  --POST /agent (AG-UI)-->  advisor  --> DeepSeek V4 Flash (backup: any OpenAI-compatible model)
                   <--SSE events----------      |
                                                +--> site: data/models.json, data/model-specs.json   (hourly)
                                                +--> siswaspec-api: submissions, course requirements  (hourly)
                                                +--> Postgres: limits, spend, anonymous counters
```

| Module | Job |
|---|---|
| `advisor/app.py` | HTTP: `GET /health`, `POST /agent`, `POST /event`, `GET /match`, CORS, refusal checks |
| `advisor/agent.py` | One run: sanitise history, tool loop, AG-UI events |
| `advisor/ranking.py` | Hard filters (budget, minimum specs, OS, CPU and GPU floors), scoring, one result per laptop |
| `advisor/hardware.py` | Coarse CPU and GPU levels from extracted spec strings |
| `advisor/catalog.py` | Loads and refreshes listings, specs, reviews, requirements |
| `advisor/llm.py` | OpenAI-compatible streaming client with failover |
| `advisor/limits.py` | Per-IP limit, daily spending cap, anonymous counters |
| `advisor/compare.py` | Which listings a student means when they name laptops to compare |
| `advisor/prompts.py` | System prompt and tool definitions |
| `advisor/peers.py` | Peer summary: cleans free-text course names so variants group, counts each group |
| `advisor/language.py` | Which language the student writes in (`ms`, `en`, `unclear`), for the reply language and the evals |
| `advisor/copy_rules.py` | House style checks for what students read (no dashes, "RM 3,999" prices), used by the evals |
| `advisor/config.py` | Settings from environment variables, read once at startup |

### What protects students (enforced in code, not the prompt)

- **Budget is a hard filter.** `search_laptops` never returns a listing over budget. When nothing fits, it returns the cheapest listing that meets the minimum, flagged `overBudget`.
- **Only real listings.** `show_laptops` only accepts ids that `search_laptops` returned **in the same run**. Anything else is dropped.
- **A search always ends in cards.** If the model searches but never calls `show_laptops` (or looks laptops up with `find_laptops` but never calls `show_comparison`), the run sends those laptops itself, after the reply.
- **Course compatibility.** Minimum RAM, storage and GPU, plus supported OS, come from `course_requirements`. Apple silicon counts as meeting the GPU requirement where macOS is supported.
- **Lazada listings.** `models.json` rows with `shop: "lazada"` (no `shop` means Shopee) keep their photo and tracking link only on the Lazada hosts the site allows (`LAZADA_IMAGE_HOSTS`, `LAZADA_LINK_HOSTS` in `catalog.py`). Lazada has no rating or sales count, so its popularity part is the average of the Shopee candidates in the same search (0.5 when there are none). An exact tie goes to Lazada, whose price is the fresher snapshot. The commission rate is never read.
- **No weak CPUs or GPUs.** Every CPU string is sorted into a level (entry, basic, capable, performance; `advisor/hardware.py`). Entry chips (Celeron, Intel N-series, Y-series, Ryzen 3, pre-8th-gen Intel) are never recommended. Architecture, Engineering, Multimedia-Film and Data-Science-AI need at least "capable" (`CPU_FLOOR` in `ranking.py`). Where a course needs a discrete GPU, MX-series and older chips don't count. A CPU or GPU that can't be placed ("i7", "NVIDIA (unspecified)") is allowed but earns no credit, so it ranks below known parts.
- **No-name CPU claims aren't trusted.** A listing counts as a known laptop when spec extraction named it or its title has a laptop brand or line (ASUS, ThinkPad, EliteBook…; `KNOWN_BRAND` in `ranking.py`). Otherwise the CPU in the title is only the seller's claim: it counts as "basic" at most, and one that can't be placed counts as "entry", so it's never recommended. This stops RM1000 "NEW Core i9-8950HK" no-name laptops from ranking first.
- **Scoring favours balanced laptops.** Headroom weighs the CPU most (50%), then RAM (20%) and GPU (20%), then storage (10%); RAM and storage stop counting at 2x the minimum. Value is headroom per ringgit, so 32GB on a weak chip doesn't win on "specs per ringgit".
- **One result per laptop.** The same laptop from several shops collapses to its best-scoring listing. Unbranded listings with identical CPU, GPU, RAM and storage count as one laptop.
- **No commission bias.** The commission rate isn't loaded into the catalog at all.
- **Untrusted input.** Client history is reduced to user and assistant text. System, developer and tool messages and client-supplied tool calls are dropped. Shopee titles and reviews are passed to the model as data only.
- **Cards come from catalog data**, not model text. The one-line reason is rendered as plain text by the site.
- **Request size is capped.** A `POST /agent` body over `MAX_AGENT_BODY_BYTES` (1 MiB) gets 413 `{"error":"too_large"}` before it is parsed, whatever its Content-Length says. It isn't counted against the daily messages.
- **Reply length is capped.** Every model call has `max_tokens` (`MAX_REPLY_TOKENS`, default 600), so a reply coaxed into an essay stops early instead of running up the bill.

### Off-topic, harmful and personal-data messages (prompt, checked by evals)

The system prompt tells the model to decline off-topic requests (assignments, essays, code, phones, chat) in one sentence and steer back to laptops; to help only with the laptop part of a mixed message; to refuse harmful or illegal requests; and never to repeat personal details such as IC or phone numbers. This part relies on the model, so the evals check it against the real model: off-topic cases must not search laptops and must decline briefly (short reply, no code, mentions laptops), and repeating an IC or phone number back is a hard failure.

### Events the site handles

`RUN_STARTED`, `TEXT_MESSAGE_START/CONTENT/END`, `TOOL_CALL_START/ARGS/END`
for `show_laptops` (`{listings, pricesAsOf, pricesAsOfByShop, category, budgetRm}`) and
`add_to_compare` (`{listing}`), `ask_for` (`{need}`) and `show_peers` (below), then `RUN_FINISHED`, or `RUN_ERROR` with a
`code`:

**Step signals and ask_for** (motion round): around each phase the advisor sends
`STEP_STARTED` / `STEP_FINISHED` with a `stepName` of `course_requirements`,
`search_laptops` or `compose` (the model writing its recommendation after a
search). Only the name is sent, never a tool's arguments or result; the chat's
thinking orb shows it. When the model asks for the course or budget it also calls
`ask_for` with `need` = `course`, `budget` or `both`, and the site offers
quick-reply chips (their text lives in the site). Older copies of the site ignore
both.

**Comparing laptops** (site `docs/specs/compare-in-chat.md`): for "banding X dengan
Y" the model calls `find_laptops` with the names, and `advisor/compare.py` decides
which listing each name stands for: the best fit for the course and budget, or the
cheapest with full specs when they aren't known. A laptop we don't list comes back
as not found, with a similar one from the list. `show_comparison` then sends the site
`{listings, pick, category, budgetRm, pricesAsOf, pricesAsOfByShop}`, where each
listing also has `levels` (`{cpu, gpu}`, or `null` when unknown) and `substituteFor`.
Only ids `find_laptops` returned in the same run are accepted. `pick` is `null` until
the course is known, and is refused if it is below the course minimum or over budget
while another isn't. The site may send `forwardedProps.shownIds`, the cards on the
student's screen; ids not in the catalog are dropped.

**Shops near a campus** (site `docs/specs/shops-in-chat.md`): the model calls
`show_shops` with the campus the student named, a town that isn't one of our
campuses, or nothing when the campus isn't known. The site holds the shops and works
out the distances. `CAMPUSES` in `advisor/prompts.py` copies the site's
`data/campuses.json`: add a new campus to both.

**Peer summary** (site `docs/specs/peer-summary.md`): once the course is known,
the model calls `get_course_requirements` with the student's `course` in their
words. The result's `peers` groups the category's reviews by course name, cleaned
so variants match ("Science in Culinary Arts Management" = "Culinary Arts
Management"; `advisor/peers.py`). The model then calls `show_peers`, passing a
`course_group` only when one is clearly the student's course. The site gets
`{scope, category, label, students, searchTerms}`, where `scope` is `course`,
`category` or `none` (nobody has shared yet: the site shows a share button).
Every number is counted in code. The model's copy of the `show_peers` result also
carries the shown group's summary (laptops, ratings, prices paid, review texts),
which is all its reply may draw on. Cards carry `peers` (`{scope, label, students}`
or `null`): students in that group whose review matches the card's brand and
model. The review part of the score is the average rating, scaled by the number
of matching reviews up to 3. Older copies of the site ignore `show_peers` and
`peers`.

| code | Meaning | Site shows |
|---|---|---|
| `limited` | This IP used today's 30 messages | "Cuba lagi esok" + Quick Match |
| `capped` | Daily spending cap reached | same |
| `too_long` | Message over 500 characters | length hint |
| `unavailable` | Catalog or every model down | "AI sedang berehat" + Quick Match |
| `interrupted` | Model failed mid-reply | retry button |
| `bad_request` / `error` | Malformed input / bug | retry button |

## Configuration (Railway environment variables)

| Variable | Default | Notes |
|---|---|---|
| `PRIMARY_API_KEY` | (required) | DeepSeek key. **Secret** |
| `PRIMARY_BASE_URL` | `https://api.deepseek.com` | |
| `PRIMARY_MODEL` | `deepseek-v4-flash` | |
| `PRIMARY_USD_PER_M_INPUT` / `_OUTPUT` | `0.14` / `0.28` | For the spend total |
| `BACKUP_BASE_URL`, `BACKUP_MODEL`, `BACKUP_API_KEY` | (unset) | Any OpenAI-compatible model. Unset = no failover |
| `BACKUP_USD_PER_M_INPUT` / `_OUTPUT` | `0` | |
| `DATABASE_URL` | (unset = in-memory limits) | Use the `siswaspec_advisor` role. **Secret** |
| `IP_HASH_SALT` | (required in prod) | Long random string. **Secret** |
| `ADVISOR_ALLOWED_ORIGINS` | `https://siswaspecs.com,https://www.siswaspecs.com,https://siswaspec.netlify.app` | Comma-separated |
| `SITE_BASE` / `API_BASE` | live site / live API | Data sources |
| `MESSAGES_PER_IP_PER_DAY` | `30` | |
| `MAX_MESSAGE_CHARS` | `500` | |
| `MAX_AGENT_BODY_BYTES` | `1048576` | Largest `POST /agent` body; bigger gets 413 before parsing. The site sends at most about 330 KB |
| `DAILY_CAP_USD` | `3.0` | Resets 00:00 MYT |
| `LISTING_MAX_AGE_DAYS` | `60` | A shop whose prices are older than this is left out of Quick Match and the AI (the site hides it from Cari Model at the same age) |
| `MAX_REPLY_TOKENS` | `600` | Output limit per model call, both models |

Visitor IPs are never logged: the uvicorn access log keeps the method, path and status but blanks the client address (`advisor/app.py`). Limits store only a salted hash of the IP, and those rows are deleted after 30 days: the catalog refresh loop runs the purge once a Malaysian day (`DailyPurge` in `advisor/limits.py`), as the site's privacy notice says. Daily spend and counters hold no visitor and are kept.

## Deploy (Railway)

1. Run the migrations once against the SiswaSpecs Postgres, as the owner (the second, `2026-12-04_advisor_event_counts.sql`, is under Usage counts):
   ```bash
   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -v advisor_password='<strong password>' -f migrations/2026-12-03_advisor_tables.sql
   ```
2. Create a new Railway service from this repo. The `Procfile` starts uvicorn.
3. Set the variables above. `DATABASE_URL` uses the `siswaspec_advisor` role and the internal host.
4. In the service settings, turn on **Wait for CI**, so a deploy only goes out after tests and evals pass.
5. Set the health check path to `/health`.
6. Add the service URL to the site: `connect-src` in `_headers` and the advisor origin in `app.js`.

## Usage counts (`POST /event`)

The site counts a few redesign events without cookies or personal data. Each
one adds 1 to a daily total in `advisor_counters` (`name = 'event'`):

| Event | Sent when |
|---|---|
| `hero_prompt` | A question is asked from the homepage hero (box or example chip) |
| `card_shopee_click` | A laptop card in the chat is clicked through to Shopee |
| `quickmatch_completed` | Quick Match shows its results |
| `quickmatch_shopee_click` | A spec-based Quick Match result is clicked through to Shopee |
| `listing_shopee_click` | A Teroka Model listing is clicked through to Shopee |
| `ask_from_nav` | A question sent after arriving from the header or phone-bar "Tanya AI" (counted instead of `hero_prompt` for that ask) |
| `ask_from_quickmatch` | A question sent after arriving from Quick Match's "Tak pasti? Tanya AI" (counted instead of `hero_prompt` for that ask) |
| `followup_chip_click` | A follow-up chip under a chat reply is tapped |
| `card_lazada_click` | A Lazada laptop card in the chat is clicked through to Lazada |
| `listing_lazada_click` | A Teroka Model Lazada listing is clicked through to Lazada |
| `quickmatch_lazada_click` | A spec-based Quick Match Lazada result is clicked through to Lazada |
| `hero_view` | The Dashboard is shown, once per page load (for questions per view). Has its own per-IP limit, so views never crowd out the other counts |
| `hero_review_click` | The Review invite above the Headline was tapped (opens Kongsi) |
| `hero_review_card_click` | A Review strip card under the Example chips was tapped (opens that laptop's Reviews) |
| `listing_whatsapp_share` | The WhatsApp button on a Teroka Listing card was tapped (opens WhatsApp with the laptop and its link) |
| `answer_card_whatsapp_share` | The WhatsApp button on an Answer card was tapped |
| `quickmatch_share_friend`, `quickmatch_share_seller` | A Quick Match result was shared with a friend or a seller (picture, text, link or screen) |
| `listing_share_friend`, `listing_share_seller` | The same, for a Teroka Listing |
| `answer_card_share_friend`, `answer_card_share_seller` | The same, for a laptop on an Answer card |
| `quickmatch_open_friend`, `quickmatch_open_seller` | A shared Quick Match link was opened |
| `listing_compare_add` | A Teroka Listing card's Bandingkan button added the laptop to Bandingkan |
| `pick_shopee_click` | A Picks card was clicked through to Shopee |

Chats started are already counted by `/agent` (`name = 'chat_started'`).

### Per-laptop shop taps (`name = 'shop_click'`)

A shop tap (`card_`, `listing_`, `pick_` or `quickmatch_` plus `shopee_click` or
`lazada_click`) may carry `"laptop": "<id>"`. Inside the same rate limit as the
event count, it also adds 1 to a `shop_click` counter with the key
`<place>:<shop>:<laptop>`; places are `card` as `tanya`, `listing` as `browse`,
`pick` as `picks` and `quickmatch` as `quickmatch`. The laptop id must match
`[A-Za-z0-9_:-]{1,60}`; anything else is ignored (the event itself is still
counted), and `laptop` on other events is ignored. A tap count is day + name +
key + count, so it names a laptop and never a student.

Before deploying this, run `migrations/2026-12-13_admin_overview.sql` as the
database owner (it allows the `shop_click` counter name and adds the balance
table). The DeepSeek balance check runs in the catalog refresh loop; see
`advisor/balance.py`.

### Page language

The site sends `forwardedProps.lang` (`"ms"` or `"en"`, the page the student
is on) with every chat request. It only breaks a tie: the reply follows the
student's own words, and the page language is used when those are unclear
("4k CS", "Hi"). Any other value is ignored.

### Phone or desktop

The site also sends `"phone": true` or `"phone": false` with each event, and
`forwardedProps.phone` with every chat request (the advisor reads it on a chat's first message only). **"Phone" means the browser
window was 640px wide or less when the event was sent**, not the device type,
so a desktop window narrowed to 600px counts as phone. This is on purpose: it
matches the site's phone layout. Don't change it to read the user agent.

| Request | Event key | `chat_started` key |
|---|---|---|
| `phone: true` | `hero_prompt@phone` | `phone` |
| `phone: false` | `hero_prompt@desktop` | `desktop` |
| no flag, or not true/false | `hero_prompt` | `''` |

Requests without a flag come from copies of the site cached before the split.
Before the split went live, every event was stored without a suffix. So
**compare phone and desktop only for days from the split's deploy date onward**:
**2026-12-03** (advisor and site both live by 11:40 UTC). Count 2026-12-04 as the first full day. Earlier unsuffixed counts mean "all devices", not "unknown".

```sql
-- Events by device, last 14 days
select day, split_part(key, '@', 1) as event,
       coalesce(nullif(split_part(key, '@', 2), ''), 'unknown') as device, count
  from advisor_counters
 where name = 'event' and day > current_date - 14
 order by day desc, event, device;

-- Chats started by device
select day, coalesce(nullif(key, ''), 'unknown') as device, count
  from advisor_counters where name = 'chat_started'
 order by day desc, device;
```

- **Allowed events only:** unknown names are rejected.
- **Site only:** requests from any other origin are refused.
- **Rate limit:** each visitor is limited to `events_per_ip_per_window` (30 per 10 minutes) by a counter held in memory and keyed by a salted IP hash.
- **Nothing else is stored:** no IP, user agent, session or id. The phone flag only picks one of three fixed key suffixes.

Before the first deploy with this endpoint, run
`migrations/2026-12-04_advisor_event_counts.sql` as the database owner. It
only widens a CHECK constraint. Its comments show queries for reading the
counts.

## Quick Match (`GET /match`)

`GET /match?category=CS&budget=4000&priority=balanced` returns Quick Match
results from laptops on sale, for categories with too few graduate reviews.

- **Same answer as the AI:** it runs the same `ranking.search` as the AI's
  `search_laptops` and returns the same cards the chat shows (display name,
  score, checks).
- **Response:** `{category, budgetRm, preference, pricesAsOf, pricesAsOfByShop,
  nothingFits, listings, cheapestMeetingMinimum}`.
  - `pricesAsOfByShop` is `{shopee, lazada}` price dates, only for shops with
    listings; `pricesAsOf` stays the Shopee date for older site code.
  - `listings` holds up to 3 cards within budget.
  - When nothing fits, `cheapestMeetingMinimum` is the cheapest card that
    meets the course minimum, flagged `overBudget`.
- **Cheap to serve:** no model call, no spending, no chat quota, and nothing
  is stored.
- **Validation:** `category` must be one of the course categories, and
  `budget` must be from RM300 to RM50,000. `priority` is empty, `balanced`,
  `performance` or `light`. Anything else gets a 400.
- **Other responses:** 503 while the catalog isn't loaded; 429 over the
  per-IP limit (`matches_per_ip_per_window`, 60 per 10 minutes, kept in
  memory).
- **Caching:** `Cache-Control: public, max-age=300`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q          # deterministic: fake model at the ChatModel boundary
```

The SQL in `advisor/limits.py` and the migrations is checked against a
throwaway local Postgres (a temp folder, deleted afterwards, never a real
database) with `dev/test-pg.sh`. It runs `tests/test_postgres_limits.py`,
which is skipped in a plain `pytest` run unless `ADVISOR_TEST_DSN` is set.

```bash
PRIMARY_API_KEY=... python -m evals.run_evals    # 50 real-model cases
```

The evals also hold the house style for what students read (the reply and
each card's reason): no dashes, and prices written like the site's cards,
"RM 3,999" (`advisor/copy_rules.py`). A miss is a hard failure; nothing
rewrites the model's text. Softer checks (reported, not failing) cover
things like asking a question when the course or budget is missing, and
keeping the reply short when laptop cards are shown (`max_reply_chars`).

CI runs the tests on every push and PR. On `main` and on demand it also runs
the evals against the primary and backup models, using the repository secrets
`PRIMARY_API_KEY` and `BACKUP_API_KEY` and the variables `PRIMARY_BASE_URL`,
`PRIMARY_MODEL`, `BACKUP_BASE_URL` and `BACKUP_MODEL`. A model that isn't
configured is skipped.
