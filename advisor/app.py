"""HTTP layer: GET /health, POST /agent (the AG-UI run endpoint), POST /event
(cookieless redesign counts) and GET /match (Quick Match without the model);
see each handler.

Order of checks for every run, cheapest first, none of which call the model:
  0. body no larger than MAX_AGENT_BODY_BYTES (else HTTP 413, before parsing)
  1. body is a valid AG-UI RunAgentInput   (else HTTP 422)
  2. catalog loaded                         (else RUN_ERROR unavailable)
  3. daily spending cap not reached         (else RUN_ERROR capped)
  4. latest message present and <= limit    (else RUN_ERROR too_long/bad_request)
  5. this IP still has messages left today  (else RUN_ERROR limited)

Refusals are sent as an AG-UI RUN_ERROR with a stable `code`, so the site can
show the right state (spec "Frontend states") from one code path.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from typing import Optional

import httpx
from ag_ui.core import RunAgentInput, RunErrorEvent, RunStartedEvent
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse

from .agent import MAX_BUDGET, MIN_BUDGET, RunRejected, RunState, quick_match, run_agent, sanitize_history
from .balance import BalanceCheck
from .catalog import Catalog, http_fetcher
from .config import Settings, load_settings
from .limits import DailyPurge, EventRateLimiter, Limits, MemoryLimits, PostgresLimits, hash_ip
from .llm import ChatModel, build_model
from .prompts import PREFERENCES

log = logging.getLogger('advisor')


def rejected_origin_group(origin: Optional[str]) -> str:
    """Fixed diagnostic groups only. Never use these for authorization."""
    if not origin or origin == 'null':
        return 'missing'
    if origin in ('https://siswaspecs.com', 'https://www.siswaspecs.com', 'https://siswaspec.netlify.app'):
        return 'production'
    if re.fullmatch(r'https://[a-z0-9-]+--siswaspec\.netlify\.app', origin):
        return 'preview'
    if re.fullmatch(r'https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]+)?', origin):
        return 'local'
    return 'other'


# Keep visitor IPs out of the logs: uvicorn's access line starts with the
# client address, so blank it and keep the method, path and status. (Limits
# only ever store a salted hash of the IP; see limits.hash_ip.)
class _NoClientAddr(logging.Filter):
    def filter(self, record):
        if isinstance(record.args, tuple) and record.args:
            record.args = ('-',) + record.args[1:]
        return True


_access_log = logging.getLogger('uvicorn.access')
if not any(isinstance(f, _NoClientAddr) for f in _access_log.filters):
    _access_log.addFilter(_NoClientAddr())

# Events the site may count with POST /event. chat_started is not here: /agent
# counts it on the server for every first message, whichever button opened the
# chat, which is more reliable than trusting the browser.
# listing_shopee_click: a Teroka Model listing opened on Shopee (mobile round).
# followup_chip_click: a follow-up chip under a chat reply tapped (motion round).
EVENTS = frozenset({'hero_prompt', 'card_shopee_click', 'quickmatch_completed', 'quickmatch_shopee_click',
                    'listing_shopee_click', 'followup_chip_click',
                    # Where an ask came from (Dashboard AI spec): the header or
                    # phone-bar "Tanya AI", or Quick Match's "Tak pasti? Tanya AI".
                    'ask_from_nav', 'ask_from_quickmatch',
                    # Lazada listings (Lazada spec): answer cards, Teroka, Quick Match.
                    'card_lazada_click', 'listing_lazada_click', 'quickmatch_lazada_click',
                    # A Dashboard page view (hero redesign spec): questions per view.
                    'hero_view',
                    # Hero (owner, 2026-12-06): the Review invite opened Kongsi;
                    # a Review strip card opened that laptop's Reviews.
                    'hero_review_click', 'hero_review_card_click',
                    # WhatsApp share (owner, 2026-12-06): the WhatsApp button on
                    # Teroka Listing cards and Answer cards; the Bandingkan
                    # toggle on Teroka Listing cards.
                    'listing_whatsapp_share', 'answer_card_whatsapp_share',
                    'listing_compare_add',
                    # Picks (admin Overview): a Shopee tap from a Picks card.
                    'pick_shopee_click',
                    # Kongsi laptop step (site spec kongsi-laptop-step.md, Q12):
                    # a Model suggestion picked, from the MacBook table or the
                    # shop list.
                    'share_spec_suggest_mac', 'share_spec_suggest_shop',
                    # Share sheet (owner, 2026-12-26): a Quick Match result, a
                    # Teroka Listing or an Answer card shared with a friend or a
                    # seller, and a shared Quick Match link opened.
                    'quickmatch_share_friend', 'quickmatch_share_seller',
                    'listing_share_friend', 'listing_share_seller',
                    'answer_card_share_friend', 'answer_card_share_seller',
                    'quickmatch_open_friend', 'quickmatch_open_seller'})
# A shop tap may carry the laptop id; it is counted per laptop as 'shop_click'
# with key <place>:<shop>:<laptop>. Nothing here identifies a student.
LAPTOP_RE = re.compile(r'[A-Za-z0-9_:-]{1,60}')
SHOP_CLICK = re.compile(r'(card|listing|pick|quickmatch)_(shopee|lazada)_click')
CLICK_PLACES = {'card': 'tanya', 'listing': 'browse', 'pick': 'picks', 'quickmatch': 'quickmatch'}
# Page views get their own per-IP limit, so many students behind one campus IP
# can't use up the limit the questions and clicks are counted under.
VIEW_EVENTS = frozenset({'hero_view'})
MAX_EVENT_BODY = 512
logging.basicConfig(level=logging.INFO, format='%(levelname)s %(name)s %(message)s')


def device_suffix(flag: object) -> str:
    """'phone' or 'desktop' from the site's true/false phone flag (a viewport
    of 640px or less). Anything else, including a missing flag from an old
    cached copy of the site, is '' (unknown). Only these three strings can
    reach a counter key, whatever the client sends."""
    if flag is True:
        return 'phone'
    if flag is False:
        return 'desktop'
    return ''


def client_ip(request: Request) -> str:
    # Railway's proxy sets X-Forwarded-For. The leftmost entry is spoofable, the
    # same trade-off siswaspec-api makes; the global spending cap is the backstop.
    fwd = request.headers.get('x-forwarded-for', '')
    return fwd.split(',')[0].strip() or (request.client.host if request.client else 'unknown')


class BodyCap:
    """Refuses a POST to `path` whose body is over `limit` bytes with 413,
    before FastAPI reads or parses it (site audit, 2026-12-08).

    Content-Length is checked first; the bytes that actually arrive are counted
    too, so a chunked upload or a wrong Content-Length can't get past. The body
    is held (at most `limit` bytes) and replayed to the app.
    """

    def __init__(self, app, path: str, limit: int):
        self.app, self.path, self.limit = app, path, limit

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope['method'] != 'POST' or scope['path'] != self.path:
            return await self.app(scope, receive, send)
        declared = dict(scope['headers']).get(b'content-length', b'')
        if declared.isdigit() and int(declared) > self.limit:
            return await self._too_large(scope, receive, send)
        chunks, size = [], 0
        while True:
            message = await receive()
            if message['type'] == 'http.disconnect':
                return
            chunk = message.get('body', b'')
            size += len(chunk)
            if size > self.limit:
                return await self._too_large(scope, receive, send)
            chunks.append(chunk)
            if not message.get('more_body'):
                break
        body = b''.join(chunks)
        sent = False

        async def replay():
            nonlocal sent
            if not sent:
                sent = True
                return {'type': 'http.request', 'body': body, 'more_body': False}
            return await receive()

        await self.app(scope, replay, send)

    async def _too_large(self, scope, receive, send):
        await JSONResponse({'error': 'too_large'}, status_code=413,
                           headers={'Connection': 'close'})(scope, receive, send)


def create_app(settings: Optional[Settings] = None, catalog: Optional[Catalog] = None,
               model: Optional[ChatModel] = None, limits: Optional[Limits] = None,
               refresh_in_background: bool = True) -> FastAPI:
    settings = settings or load_settings()
    catalog = catalog or Catalog(http_fetcher(settings.site_base, settings.api_base,
                                              max_age_days=settings.listing_max_age_days),
                                 settings.catalog_refresh_seconds)
    model = model or build_model(settings.primary, settings.backup, settings.llm_timeout_seconds)
    if limits is None:
        limits = PostgresLimits(settings.database_url) if settings.database_url else MemoryLimits()
        if not settings.database_url:
            log.warning('DATABASE_URL not set: limits are in memory and reset on restart')
    if not settings.ip_hash_salt:
        log.warning('IP_HASH_SALT not set: IP hashes are unsalted')

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        task = None
        check = None
        if refresh_in_background:
            purge = DailyPurge(limits)
            # One shared HTTP client, closed on shutdown.
            check = BalanceCheck(limits, settings.primary, settings.daily_cap_usd,
                                 client_factory=httpx.AsyncClient)

            async def loop():
                while True:
                    await catalog.ensure_fresh()
                    await purge.run_if_due()
                    await check.run_if_due()
                    await asyncio.sleep(60)
            task = asyncio.create_task(loop())
        yield
        if task:
            task.cancel()
        if check:
            await check.aclose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Starlette runs the last-added middleware first. BodyCap goes in before
    # CORS so CORS wraps it: a 413 still carries the CORS headers and the site
    # sees the status instead of an opaque network error.
    app.add_middleware(BodyCap, path='/agent', limit=settings.max_agent_body_bytes)
    app.add_middleware(CORSMiddleware, allow_origins=settings.allowed_origins,
                       allow_methods=['GET', 'POST'], allow_headers=['Content-Type', 'Accept'],
                       max_age=600)
    app.state.catalog, app.state.limits = catalog, limits

    async def bg(fn, *args):
        """Limits may hit Postgres; keep that off the event loop and never let a
        counter failure break a student's chat."""
        try:
            return await asyncio.to_thread(fn, *args)
        except Exception as err:
            log.warning('limits call %s failed: %s', getattr(fn, '__name__', fn), type(err).__name__)
            return None

    event_limiter = EventRateLimiter(settings.events_per_ip_per_window, settings.event_window_seconds)
    view_limiter = EventRateLimiter(settings.events_per_ip_per_window, settings.event_window_seconds)

    # Keep only bounded, process-local counts. Log at most once per minute
    # even during a burst of rejected requests.
    rejected_counts = {}
    next_report = 0.0

    @app.post('/event')
    async def event(request: Request):
        """Count one allowlisted event for today. Nothing else is kept: no IP,
        user agent, session or id, and no other field of the body except a true/false
        "phone" flag, which only picks one of three key suffixes (device_suffix).

        The site sends it with navigator.sendBeacon, which posts text/plain
        (no CORS preflight) and never reads the reply. So the Origin header is
        checked here instead of relying on CORS, and a visitor over the rate
        limit still gets 204 (their extra events are just not counted).
        """
        nonlocal next_report
        origin = request.headers.get('origin')
        if origin not in settings.allowed_origins:
            group = rejected_origin_group(origin)
            rejected_counts[group] = rejected_counts.get(group, 0) + 1
            now = time.monotonic()
            if now >= next_report:
                log.info('Rejected event origins since startup: %s', dict(rejected_counts))
                next_report = now + 60
            return Response(status_code=403)
        body = await request.body()
        if len(body) > MAX_EVENT_BODY:
            return Response(status_code=413)
        try:
            data = json.loads(body)
            name = data.get('name')
        except (ValueError, AttributeError):
            return Response(status_code=400)
        if not isinstance(name, str) or name not in EVENTS:
            return Response(status_code=400)
        suffix = device_suffix(data.get('phone'))
        key = f'{name}@{suffix}' if suffix else name
        limiter = view_limiter if name in VIEW_EVENTS else event_limiter
        if limiter.allow(hash_ip(client_ip(request), settings.ip_hash_salt)):
            await bg(limits.count, 'event', key)
            laptop = data.get('laptop')
            click = SHOP_CLICK.fullmatch(name)
            if click and isinstance(laptop, str) and LAPTOP_RE.fullmatch(laptop):
                await bg(limits.count, 'shop_click',
                         f'{CLICK_PLACES[click.group(1)]}:{click.group(2)}:{laptop}')
        return Response(status_code=204)

    match_limiter = EventRateLimiter(settings.matches_per_ip_per_window, settings.event_window_seconds)

    @app.get('/match')
    async def match(request: Request, category: str = '', budget: str = '', priority: str = ''):
        """Quick Match results from laptops on sale: deterministic, no model
        call, nothing stored. A plain GET with no custom headers, so the
        browser sends no CORS preflight."""
        if not catalog.ready:
            await catalog.ensure_fresh()
            if not catalog.ready:
                return JSONResponse({'error': 'unavailable'}, status_code=503)
        data = catalog.data
        try:
            budget_rm = float(budget)
        except ValueError:
            budget_rm = float('nan')
        if category not in data.requirements or not MIN_BUDGET <= budget_rm <= MAX_BUDGET:
            return JSONResponse({'error': 'bad_request'}, status_code=400)
        if priority not in ('', *PREFERENCES):
            return JSONResponse({'error': 'bad_request'}, status_code=400)
        if not match_limiter.allow(hash_ip(client_ip(request), settings.ip_hash_salt)):
            return JSONResponse({'error': 'limited'}, status_code=429)
        body = quick_match(data, category, budget_rm, priority or None)
        # Prices change at most hourly; a short cache saves repeat work.
        return JSONResponse(body, headers={'Cache-Control': f'public, max-age={catalog.cache_seconds()}'})

    @app.get('/health')
    async def health():
        capped = await bg(limits.capped, settings.daily_cap_usd)
        ready = catalog.ready
        return {'ok': ready and capped is False, 'catalogReady': ready, 'capped': bool(capped),
                'catalogDegraded': catalog.degraded or not ready, 'lastCatalogSuccess': catalog.last_success}

    @app.post('/agent')
    async def agent(input_data: RunAgentInput, request: Request):
        encoder = EventEncoder(accept=request.headers.get('accept'))

        def refuse(code: str, message: str):
            async def gen():
                yield encoder.encode(RunStartedEvent(thread_id=input_data.thread_id, run_id=input_data.run_id))
                yield encoder.encode(RunErrorEvent(code=code, message=message))
            return StreamingResponse(gen(), media_type=encoder.get_content_type())

        if not catalog.ready:
            await catalog.ensure_fresh()
            if not catalog.ready:
                return refuse('unavailable', 'The advisor is resting. Try Quick Match.')
        # Fail closed: if the cap can't be checked, treat it as reached.
        capped = await bg(limits.capped, settings.daily_cap_usd)
        if capped is None or capped:
            if capped:
                await bg(limits.count, 'limit_hit', 'capped')
            return refuse('capped', 'Daily limit reached. Try again tomorrow, or use Quick Match.')
        try:
            history = sanitize_history(input_data, settings.history_window, settings.max_message_chars)
        except RunRejected as err:
            return refuse(err.code, err.message)
        allowed = await bg(limits.take_message, hash_ip(client_ip(request), settings.ip_hash_salt),
                           settings.messages_per_ip_per_day)
        if not allowed:
            await bg(limits.count, 'limit_hit', 'ip')
            return refuse('limited', 'You have used today\'s messages. Try again tomorrow, or use Quick Match.')

        state = RunState(data=catalog.data)
        if len(history) == 1:
            props = input_data.forwarded_props
            await bg(limits.count, 'chat_started',
                     device_suffix(props.get('phone') if isinstance(props, dict) else None))

        async def stream():
            try:
                async for event in run_agent(input_data, state.data, model, history,
                                             settings.max_tool_rounds, state):
                    yield encoder.encode(event)
            finally:
                await bg(limits.add_spend, state.cost_usd)
                for cat in state.categories_asked:
                    await bg(limits.count, 'category', cat)
                for lid in state.shown:
                    await bg(limits.count, 'recommended', lid)
                if state.failover:
                    await bg(limits.count, 'failover', '')

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={'Cache-Control': 'no-store', 'X-Accel-Buffering': 'no'})

    return app


def _lazy_app():
    return create_app()


# `uvicorn advisor.app:app` in production. Built lazily so importing this
# module in tests doesn't need production settings.
def __getattr__(name):
    if name == 'app':
        global app
        app = _lazy_app()
        return app
    raise AttributeError(name)
