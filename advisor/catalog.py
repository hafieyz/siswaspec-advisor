"""The advisor's read-only view of SiswaSpecs data.

Five sources, all owned elsewhere (spec Q20: one source of truth, no copies in
this repo):
  - listings:     <site>/data/models.json        (Shopee refresh job + Lazada fetch)
  - specs:        <site>/data/model-specs.json   (spec-extraction workflow)
  - reviews:      <api>/api/submissions          (siswaspec-api)
  - requirements: <api>/api/course-requirements  (siswaspec-api)
  - Shopee picks: <site>/data/shopee-picks.json  (hand-chosen, changed by PR)

Everything is held in memory and refreshed hourly. A failed refresh keeps the
last good copy, so a flaky source degrades freshness, not availability.

All of this text is third-party data. Nothing here is ever treated as an
instruction; it is only filtered, scored and passed on as data.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

from urllib.parse import urlsplit

import httpx

log = logging.getLogger('advisor.catalog')

OS_VALUES = ('windows', 'macos', 'chromeos', 'linux')

# Lazada rows (shop "lazada", written by the site's Lazada fetch). Their photo
# and tracking link are kept only on these hosts; the site's CSP and allow-lists
# name the same ones.
# Must match the site's app.js LAZADA_IMAGE_HOSTS (and its _headers img-src).
LAZADA_IMAGE_HOSTS = ('my-live-01.slatic.net', 'filebroker-cdn.lazada.com.my', 'sg-test-11.slatic.net')
LAZADA_LINK_HOSTS = ('c.lazada.com.my', 's.lazada.com.my', 'www.lazada.com.my')


def _price(raw) -> Optional[float]:
    """A review's price in RM, or None when missing or not a sensible number."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw) if 0 < raw < 100000 else None


def _on_host(raw, hosts) -> Optional[str]:
    """raw if it is an https URL on one of hosts, else None."""
    if not isinstance(raw, str):
        return None
    try:
        u = urlsplit(raw)
    except ValueError:
        return None
    return raw if u.scheme == 'https' and (u.hostname or '') in hosts else None


@dataclass(frozen=True)
class Listing:
    id: str
    name: str
    price_rm: float
    url: Optional[str]
    image_hash: Optional[str]
    rating_star: Optional[float]
    sold: Optional[int]
    shop_name: Optional[str]
    ram_gb: Optional[int]
    storage_gb: Optional[int]
    cpu: Optional[str]
    gpu: Optional[str]
    os: Optional[str]
    multi_variant: bool
    # Clean product name from spec extraction ("ASUS Vivobook 15 X1504VA"),
    # built only from title words and validated there. None when unknown.
    display_name: Optional[str] = None
    # "shopee" (also every row without a shop field) or "lazada".
    shop: str = 'shopee'
    # Lazada's full photo URL, only on LAZADA_IMAGE_HOSTS. Shopee uses image_hash.
    image_url: Optional[str] = None
    # The Shopee pick this row prices (site data/shopee-picks.json), else None.
    pick_id: Optional[str] = None
    price_checked_at: Optional[str] = None
    expires_at: Optional[datetime] = None

    @property
    def usable(self) -> bool:
        """Spec Q12: listings without clear RAM or CPU are never recommended."""
        return bool(self.ram_gb and self.cpu)

    @property
    def apple_silicon(self) -> bool:
        return self.os == 'macos' and bool(re.search(r'\bM\d\b', self.cpu or ''))


@dataclass(frozen=True)
class Review:
    laptop_brand: str
    laptop_model: str
    course_category: str
    rating: int
    review_text: str
    university: str
    # Free text as the student typed it ("Sarjana Muda Sains Komputer"); the
    # peer summary groups on peers.clean_course of it.
    course: str = ''
    price_rm: Optional[float] = None


@dataclass(frozen=True)
class Requirement:
    category: str
    min_ram_gb: int
    needs_discrete_gpu: bool
    min_storage_gb: int
    description: str
    typical_software: tuple[str, ...]
    supported_os: tuple[str, ...]


# Shopee picks (site docs/specs/shopee-picks.md): hand-chosen listings from the
# site's data/shopee-picks.json, chosen on fit, never on commission. Phase 1
# has no price, so they only ever appear with the course step, never in the
# budget ranking. Their tracking link is kept only on this host (the site's
# app.js PICK_LINK_HOST).
PICK_LINK_HOSTS = ('invl.me',)
# A pick's price is shown only within this many hours of its last check
# (spec: 48 hours, counted from the real check time).
PICK_PRICE_MAX_AGE_HOURS = 48


@dataclass(frozen=True)
class Pick:
    id: str
    name: str
    variant: str
    courses: tuple[str, ...]
    why: str
    why_ms: str
    shop_name: str
    url: str


def _str(v, limit) -> str:
    return v[:limit] if isinstance(v, str) else ''


def build_picks(doc) -> tuple[Pick, ...]:
    """Pure: the picks file in, the picks with a usable link out, in file order."""
    rows = doc.get('picks') if isinstance(doc, dict) else None
    out = []
    for p in rows if isinstance(rows, list) else []:
        if not isinstance(p, dict):
            continue
        url = _on_host(p.get('deeplink'), PICK_LINK_HOSTS)
        pid, name = _str(p.get('id'), 80), _str(p.get('name'), 60)
        courses = tuple(c for c in p.get('courses') or [] if isinstance(c, str)) if isinstance(p.get('courses'), list) else ()
        if not (url and pid and name and courses):
            continue
        out.append(Pick(id=pid, name=name, variant=_str(p.get('variant'), 80), courses=courses,
                        why=_str(p.get('why'), 160), why_ms=_str(p.get('whyMs'), 160),
                        shop_name=_str(p.get('shopName'), 80), url=url))
    return tuple(out)


@dataclass
class CatalogData:
    listings: dict[str, Listing] = field(default_factory=dict)
    reviews: list[Review] = field(default_factory=list)
    requirements: dict[str, Requirement] = field(default_factory=dict)
    image_base: str = ''
    prices_as_of: Optional[str] = None
    # Price date per shop with listings ({'shopee': iso, 'lazada': iso}): the
    # two shops are fetched on different days.
    prices_as_of_by_shop: dict[str, str] = field(default_factory=dict)
    picks: tuple[Pick, ...] = ()
    # Picks the daily price job could not find in the feed: hidden (their
    # link may be dead).
    missing_picks: frozenset = frozenset()


def _num(v, cast):
    try:
        return cast(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _age_days(iso, now: datetime) -> Optional[int]:
    """Calendar days from an ISO date to now (UTC), or None if unreadable."""
    try:
        dt = datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (now.astimezone(timezone.utc).date() - dt.astimezone(timezone.utc).date()).days


def _age_hours(iso, now: datetime) -> Optional[float]:
    """Hours from an ISO timestamp to now, or None if unreadable or in the future."""
    try:
        dt = datetime.fromisoformat(str(iso).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    hours = (now - dt).total_seconds() / 3600
    return hours if hours >= -1 else None


def build_catalog(models_doc: dict, specs_doc: dict, submissions: list,
                  requirements: list, max_age_days: Optional[int] = None,
                  now: Optional[datetime] = None, picks_doc=None) -> CatalogData:
    """Pure: raw JSON documents in, validated catalog out. Bad rows are skipped.

    With max_age_days, a shop whose fetch date is older than that is left out
    altogether: a months-old price is a wrong price. The site hides the same
    listings from Cari Model. A shop with no readable date is kept."""
    specs = (specs_doc or {}).get('specs') or {}
    doc = models_doc or {}
    shop_dates = {'shopee': doc.get('shopee_generated_at') or doc.get('generated_at'),
                  'lazada': doc.get('lazada_generated_at')}
    stale = set()
    if max_age_days is not None:
        when = now or datetime.now(timezone.utc)
        for shop_name, iso in shop_dates.items():
            age = _age_days(iso, when) if iso else None
            if age is not None and age > max_age_days:
                stale.add(shop_name)
    listings: dict[str, Listing] = {}
    for m in (models_doc or {}).get('models') or []:
        if not isinstance(m, dict):
            continue
        lid, name, price = m.get('id'), m.get('name'), _num(m.get('priceRm'), float)
        if not (isinstance(lid, str) and lid and isinstance(name, str) and name and price and price > 0):
            continue
        s = specs.get(lid) or {}
        os_ = s.get('os') if s.get('os') in OS_VALUES else None
        shop = 'lazada' if m.get('shop') == 'lazada' else 'shopee'
        if shop in stale:
            continue
        # A used laptop is never ranked as if it were new: left out.
        if m.get('used') is True:
            continue
        pick_id = m.get('pickId') if shop == 'shopee' and isinstance(m.get('pickId'), str) and m['pickId'] else None
        if shop == 'shopee':
            # Every Shopee row (the whole Involve Asia feed, picks or not) is
            # shown only with an invl.me link and a price checked within the
            # last 48 hours (site docs/specs/shopee-picks.md, Whole feed).
            url = _on_host(m.get('url'), PICK_LINK_HOSTS)
            checked_now = now or datetime.now(timezone.utc)
            hours = _age_hours(m.get('priceCheckedAt'), checked_now)
            if not url or hours is None or hours > PICK_PRICE_MAX_AGE_HOURS:
                continue
        else:
            url = _on_host(m.get('url'), LAZADA_LINK_HOSTS)
        # Don't let a previously accepted price outlive its source during an outage.
        checked = m.get('priceCheckedAt') if shop == 'shopee' else shop_dates[shop]
        expiry = None
        if shop == 'shopee':
            expiry = checked_now + timedelta(hours=PICK_PRICE_MAX_AGE_HOURS - hours)
        elif max_age_days is not None and checked:
            today = now or datetime.now(timezone.utc)
            age = _age_days(checked, today)
            if age is not None:
                midnight = today.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                expiry = midnight + timedelta(days=max_age_days + 1 - age)
        listings[lid] = Listing(
            price_checked_at=checked, expires_at=expiry,
            id=lid, name=name, price_rm=price, url=url,
            image_hash=m.get('imageHash') if isinstance(m.get('imageHash'), str) else None,
            rating_star=_num(m.get('ratingStar'), float), sold=_num(m.get('sold'), int),
            shop_name=m.get('shopName') if isinstance(m.get('shopName'), str) else None,
            ram_gb=_num(s.get('ramGb'), int), storage_gb=_num(s.get('storageGb'), int),
            cpu=s.get('cpu') if isinstance(s.get('cpu'), str) else None,
            gpu=s.get('gpu') if isinstance(s.get('gpu'), str) else None,
            os=os_,
            # "Dari RM X" (priceFrom) is the cheapest variant's price.
            multi_variant=m.get('priceFrom') is True or (s.get('multiVariant') is True and not pick_id),
            display_name=s['displayName'] if isinstance(s.get('displayName'), str) and 0 < len(s['displayName']) <= 60 else None,
            shop=shop,
            image_url=_on_host(m.get('imageUrl'), LAZADA_IMAGE_HOSTS) if shop == 'lazada' else None,
            pick_id=pick_id,
        )

    reviews = []
    for r in submissions or []:
        try:
            reviews.append(Review(
                laptop_brand=str(r['laptopBrand']), laptop_model=str(r['laptopModel']),
                course_category=str(r['courseCategory']), rating=int(r['rating']),
                review_text=str(r.get('reviewText') or '')[:400],
                university=str(r.get('university') or ''),
                course=str(r.get('course') or '')[:160],
                price_rm=_price(r.get('priceRm')),
            ))
        except (KeyError, TypeError, ValueError):
            continue

    reqs: dict[str, Requirement] = {}
    for q in requirements or []:
        try:
            os_list = tuple(o for o in q.get('supportedOs') or ['windows', 'macos'] if o in OS_VALUES)
            reqs[str(q['category'])] = Requirement(
                category=str(q['category']), min_ram_gb=int(q['minRamGb']),
                needs_discrete_gpu=bool(q['needsDiscreteGpu']), min_storage_gb=int(q['minStorageGb']),
                description=str(q.get('description') or ''),
                typical_software=tuple(str(x) for x in q.get('typicalSoftware') or []),
                supported_os=os_list or ('windows', 'macos'),
            )
        except (KeyError, TypeError, ValueError):
            continue

    shops = {x.shop for x in listings.values() if x.usable}
    by_shop = {shop_name: str(iso) for shop_name, iso in shop_dates.items()
               if shop_name in shops and iso}
    prices_as_of = doc.get('generated_at')
    # With a shop dropped, the one date quoted must be a shop still listed.
    if stale and len(by_shop) == 1:
        prices_as_of = next(iter(by_shop.values()))
    return CatalogData(
        listings=listings, reviews=reviews, requirements=reqs,
        image_base=str(doc.get('image_base') or ''),
        prices_as_of=prices_as_of,
        prices_as_of_by_shop=by_shop,
        picks=build_picks(picks_doc),
        missing_picks=frozenset(x for x in ((doc.get('shopee_picks') or {}).get('missing') or []) if isinstance(x, str))
        if isinstance(doc.get('shopee_picks'), dict) else frozenset(),
    )


Fetcher = Callable[[], Awaitable[CatalogData]]


def http_fetcher(site_base: str, api_base: str, timeout: float = 20.0,
                 max_age_days: Optional[int] = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None) -> Fetcher:
    async def fetch() -> CatalogData:
        # Redirects are followed: Netlify sends an old site address to the
        # primary domain, and stopping at that 301 would lose the laptop list.
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True,
                                     transport=transport) as client:
            async def get(url, default):
                try:
                    r = await client.get(url)
                    r.raise_for_status()
                    return r.json()
                except Exception as err:  # one source failing must not sink the rest
                    log.warning('catalog source failed: %s (%s)', url, type(err).__name__)
                    return default
            models, specs, subs, reqs, picks = await asyncio.gather(
                get(f'{site_base}/data/models.json', None),
                get(f'{site_base}/data/model-specs.json', {}),
                get(f'{api_base}/api/submissions', []),
                get(f'{api_base}/api/course-requirements', []),
                get(f'{site_base}/data/shopee-picks.json', None),
            )
            if models is None:
                raise RuntimeError('models.json unavailable')
            return build_catalog(models, specs, subs, reqs, max_age_days=max_age_days, picks_doc=picks)
    return fetch


class Catalog:
    """Holds the current CatalogData and refreshes it on a schedule."""

    def __init__(self, fetcher: Fetcher, refresh_seconds: int = 3600):
        self._fetch = fetcher
        self._refresh_seconds = refresh_seconds
        self._data: Optional[CatalogData] = None
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()
        self._next_expiry: Optional[datetime] = None
        self.last_success: Optional[str] = None
        self.degraded = False

    def _install(self, data: CatalogData) -> None:
        self._data = data
        self._next_expiry = min((x.expires_at for x in data.listings.values() if x.expires_at), default=None)

    def _expire(self, now: datetime) -> None:
        data = self._data
        if not data or not self._next_expiry or now < self._next_expiry:
            return
        live = {k: x for k, x in data.listings.items() if not x.expires_at or x.expires_at > now}
        shops = {x.shop for x in live.values() if x.usable}
        dates = {k: v for k, v in data.prices_as_of_by_shop.items() if k in shops}
        self._install(replace(data, listings=live, prices_as_of_by_shop=dates,
                              prices_as_of=next(iter(dates.values())) if len(dates) == 1 else data.prices_as_of))
        self.degraded = True

    def cache_seconds(self) -> int:
        if self._next_expiry is None:
            return 300
        return max(0, min(300, int((self._next_expiry - datetime.now(timezone.utc)).total_seconds())))

    @property
    def data(self) -> Optional[CatalogData]:
        self._expire(datetime.now(timezone.utc))
        return self._data

    @property
    def ready(self) -> bool:
        data = self.data
        return bool(data and data.requirements and any(x.usable for x in data.listings.values()))

    async def refresh(self) -> None:
        async with self._lock:
            try:
                data = await self._fetch()
                if not data.requirements or not any(x.usable for x in data.listings.values()):
                    raise ValueError('no course requirements or usable laptops')
                if self._data and self._data.requirements.keys() - data.requirements.keys():
                    raise ValueError('incomplete course requirements')
            except Exception as err:
                self.degraded = True
                log.warning('catalog refresh failed, keeping last good copy: %s', err)
                return
            # The API can time out on its own (2026-12-14): a copy without course
            # requirements or usable laptops is never swapped in (checked above),
            # and nothing new is stored, so the next call retries.
            self._install(data)
            self.degraded = False
            self.last_success = datetime.now(timezone.utc).isoformat()
            self._loaded_at = time.monotonic()
            log.info('catalog loaded: %d listings (%d usable), %d reviews, %d categories',
                     len(data.listings), sum(1 for x in data.listings.values() if x.usable),
                     len(data.reviews), len(data.requirements))

    async def ensure_fresh(self) -> None:
        if self._data is None or time.monotonic() - self._loaded_at > self._refresh_seconds:
            await self.refresh()
