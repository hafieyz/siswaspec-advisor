# siswaspec-advisor

"Tanya SiswaSpecs": the AI laptop advisor behind the SiswaSpecs site. A student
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
| `advisor/app.py` | HTTP: `GET /health`, `POST /agent`, CORS, refusal checks |
| `advisor/agent.py` | One run: sanitise history, tool loop, AG-UI events |
| `advisor/ranking.py` | Hard filters (budget, minimum specs, OS, GPU) and scoring |
| `advisor/catalog.py` | Loads and refreshes listings, specs, reviews, requirements |
| `advisor/llm.py` | OpenAI-compatible streaming client with failover |
| `advisor/limits.py` | Per-IP limit, daily spending cap, anonymous counters |
| `advisor/prompts.py` | System prompt and tool definitions |

### What protects students (enforced in code, not the prompt)

- **Budget is a hard filter.** `search_laptops` never returns a listing over budget. When nothing fits, it returns the cheapest listing that meets the minimum, flagged `overBudget`.
- **Only real listings.** `show_laptops` only accepts ids that `search_laptops` returned **in the same run**. Anything else is dropped.
- **Course compatibility.** Minimum RAM, storage and GPU, plus supported OS, come from `course_requirements`. Apple silicon counts as meeting the GPU requirement where macOS is supported.
- **No commission bias.** The commission rate isn't loaded into the catalog at all.
- **Untrusted input.** Client history is reduced to user and assistant text. System, developer and tool messages and client-supplied tool calls are dropped. Shopee titles and reviews are passed to the model as data only.
- **Cards come from catalog data**, not model text. The one-line reason is rendered as plain text by the site.

### Events the site handles

`RUN_STARTED`, `TEXT_MESSAGE_START/CONTENT/END`, `TOOL_CALL_START/ARGS/END`
for `show_laptops` (`{listings, pricesAsOf, category, budgetRm}`) and
`add_to_compare` (`{listing}`), then `RUN_FINISHED`, or `RUN_ERROR` with a
`code`:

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
| `ADVISOR_ALLOWED_ORIGINS` | `https://siswaspec.netlify.app` | Comma-separated |
| `SITE_BASE` / `API_BASE` | live site / live API | Data sources |
| `MESSAGES_PER_IP_PER_DAY` | `30` | |
| `MAX_MESSAGE_CHARS` | `500` | |
| `DAILY_CAP_USD` | `3.0` | Resets 00:00 MYT |

## Deploy (Railway)

1. Run the migration once against the SiswaSpecs Postgres, as the owner:
   ```bash
   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -v advisor_password='<strong password>' -f migrations/2026-12-03_advisor_tables.sql
   ```
2. Create a new Railway service from this repo. The `Procfile` starts uvicorn.
3. Set the variables above. `DATABASE_URL` uses the `siswaspec_advisor` role and the internal host.
4. In the service settings, turn on **Wait for CI**, so a deploy only goes out after tests and evals pass.
5. Set the health check path to `/health`.
6. Add the service URL to the site: `connect-src` in `_headers` and the advisor origin in `app.js`.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q          # deterministic: fake model at the ChatModel boundary
```

```bash
PRIMARY_API_KEY=... python -m evals.run_evals    # 30 real-model cases
```

CI runs the tests on every push and PR. On `main` and on demand it also runs
the evals against the primary and backup models, using the repository secrets
`PRIMARY_API_KEY` and `BACKUP_API_KEY` and the variables `PRIMARY_BASE_URL`,
`PRIMARY_MODEL`, `BACKUP_BASE_URL` and `BACKUP_MODEL`. A model that isn't
configured is skipped.
