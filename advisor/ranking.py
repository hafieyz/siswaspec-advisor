"""Hard filters, scoring and review matching (spec Q16, Q17, Q26).

Everything that protects the student is enforced HERE, in code, never only in
the prompt:
  - nothing over budget (budget is a hard filter, the same rule as Quick Match)
  - nothing below the category minimum
  - nothing on an OS the course software can't run (Chromebooks out for
    Windows-only courses)
  - nothing without extracted RAM and CPU
  - nothing with a CPU known to be below the category's floor (no Celeron or
    Intel N95 for anyone; nothing below "capable" for Revit, SOLIDWORKS,
    Premiere or model training)
  - nothing with a discrete GPU known to be too weak where the course needs
    one (an MX330 is "discrete" but nowhere near 4GB VRAM)
  - one result per laptop, so the same model from three shops can't fill
    every slot

The affiliate commission rate is not part of Listing at all, so it cannot leak
into ranking by accident.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional

from .catalog import CatalogData, Listing, Requirement, Review
from .hardware import cpu_level, gpu_level

TOP_N = 3

WEIGHTS = {'headroom': 40, 'value': 30, 'shopee': 15, 'reviews': 15}

# Lowest CPU level (advisor/hardware.py) each category accepts. Heavy software
# (BIM, CAD, video editing, model training) needs at least "capable"; everyone
# else needs at least "basic", which rules out Celeron/N-series/Y-series and
# pre-8th-gen chips for a laptop meant to last a degree.
CPU_FLOOR = {
    'Architecture': 2, 'Engineering': 2, 'Multimedia-Film': 2, 'Data-Science-AI': 2,
}
DEFAULT_CPU_FLOOR = 1

# Where a course needs a discrete GPU, the GPU must be at least "entry"
# (GTX 1650 / RTX 3050 class, about 4GB VRAM). MX and older chips fail.
GPU_FLOOR_WHEN_REQUIRED = 1

_CPU_CREDIT = {0: 0.0, 1: 1 / 3, 2: 2 / 3, 3: 1.0}
_GPU_CREDIT = {0: 0.0, 1: 0.5, 2: 1.0}


def cpu_floor(category: str) -> int:
    return CPU_FLOOR.get(category, DEFAULT_CPU_FLOOR)


def meets_cpu(listing: Listing, req: Requirement) -> bool:
    """Fails only when the CPU is KNOWN to be below the floor.

    A vague string ("i7", "Core i5") can't be placed, and rejecting all of them
    would drop a fifth of the catalog. Instead an unknown CPU passes the filter
    but earns no CPU headroom, so it ranks below laptops whose CPU is known.
    """
    level = cpu_level(listing.cpu)
    return level is None or level >= cpu_floor(req.category)


@dataclass(frozen=True)
class Scored:
    listing: Listing
    score: float
    parts: dict[str, float]
    reviews: list[Review]


def meets_gpu(listing: Listing, req: Requirement) -> bool:
    """Decision 2 (2026-12-03): Apple silicon satisfies needsDiscreteGpu when the
    category supports macOS. Otherwise a discrete GPU must be reported."""
    if not req.needs_discrete_gpu:
        return True
    if listing.gpu:
        # Known-weak discrete GPUs fail; "NVIDIA (unspecified)" passes with no
        # GPU headroom (see meets_cpu for why unknown isn't rejected).
        level = gpu_level(listing.gpu)
        return level is None or level >= GPU_FLOOR_WHEN_REQUIRED
    return listing.apple_silicon and 'macos' in req.supported_os


def passes_specs(listing: Listing, req: Requirement) -> bool:
    """Everything except budget. Unknown values fail: we never assume."""
    return (listing.usable
            and listing.ram_gb >= req.min_ram_gb
            and listing.storage_gb is not None and listing.storage_gb >= req.min_storage_gb
            and listing.os is not None and listing.os in req.supported_os
            and meets_gpu(listing, req)
            and meets_cpu(listing, req))


def _norm(text: str) -> str:
    return re.sub(r'[^a-z0-9]', '', text.lower())


def matching_reviews(listing: Listing, reviews: list[Review]) -> list[Review]:
    """Spec Q13: attach a review only when brand AND model line clearly match.

    The model line is the first two words of the reviewed model, e.g.
    "ThinkPad E14" from "ThinkPad E14 Gen 5". Both must appear in the title.
    """
    title = _norm(listing.name)
    out = []
    for r in reviews:
        brand = _norm(r.laptop_brand)
        line_words = r.laptop_model.split()[:2]
        line = _norm(' '.join(line_words))
        if len(brand) >= 2 and len(line) >= 4 and brand in title and line in title:
            out.append(r)
    return out


def _cpu_credit(listing: Listing) -> float:
    return _CPU_CREDIT.get(cpu_level(listing.cpu), 0.0)


def _gpu_credit(listing: Listing) -> float:
    if listing.gpu:
        return _GPU_CREDIT.get(gpu_level(listing.gpu), 0.0)
    return 2 / 3 if listing.apple_silicon else 0.0


def _headroom(listing: Listing, req: Requirement, preference: Optional[str]) -> float:
    """0..1: how far past the course minimum this laptop is, across the parts
    that matter. RAM and storage stop counting at 2x the minimum and weigh less
    than the CPU, so 32GB on an old chip can't outscore 16GB on a fast one."""
    ram = min(listing.ram_gb / req.min_ram_gb, 2.0) - 1.0
    storage = min(listing.storage_gb / req.min_storage_gb, 2.0) - 1.0
    # The CPU carries the most weight: RAM and storage past the minimum are
    # nice to have, but an old or low-power CPU is what makes a laptop feel
    # slow in year three. "performance" shifts weight to the GPU.
    if preference == 'performance':
        w = {'ram': 0.15, 'storage': 0.05, 'cpu': 0.40, 'gpu': 0.40}
    else:
        w = {'ram': 0.20, 'storage': 0.10, 'cpu': 0.50, 'gpu': 0.20}
    return (w['ram'] * ram + w['storage'] * storage
            + w['cpu'] * _cpu_credit(listing) + w['gpu'] * _gpu_credit(listing))


def _shopee(listing: Listing) -> float:
    rating = (listing.rating_star or 0) / 5
    sold = min(math.log10((listing.sold or 0) + 1) / 4, 1.0)
    return 0.6 * rating + 0.4 * sold


def score_all(candidates: list[Listing], req: Requirement, reviews: list[Review],
              preference: Optional[str]) -> list[Scored]:
    if not candidates:
        return []
    # Value is headroom per ringgit, so it rewards the same balanced specs
    # headroom does instead of raw GB counts.
    headroom = {c.id: _headroom(c, req, preference) for c in candidates}
    value = {c.id: (0.2 + headroom[c.id]) / c.price_rm for c in candidates}
    best_value = max(value.values())
    out = []
    for c in candidates:
        matched = matching_reviews(c, reviews)
        parts = {
            'headroom': WEIGHTS['headroom'] * headroom[c.id],
            'value': WEIGHTS['value'] * value[c.id] / best_value,
            'shopee': WEIGHTS['shopee'] * _shopee(c),
            'reviews': WEIGHTS['reviews'] * (sum(r.rating for r in matched) / (5 * len(matched)) if matched else 0),
        }
        parts = {k: round(v, 1) for k, v in parts.items()}
        out.append(Scored(c, round(sum(parts.values()), 1), parts, matched))
    out.sort(key=lambda s: (-s.score, s.listing.price_rm, s.listing.id))
    return out


def laptop_key(listing: Listing) -> tuple:
    """Listings of the same laptop from different shops share this key.

    Branded listings: the clean name plus the extracted specs. Unbranded ones
    (no clean name) are grouped on specs alone: resellers retitle the same
    generic laptop freely, and two no-name laptops with identical CPU, GPU,
    RAM and storage are the same choice for a student anyway.
    """
    name = _norm(listing.display_name) if listing.display_name else ''
    return (name, _norm(listing.cpu or ''), _norm(listing.gpu or ''), listing.ram_gb, listing.storage_gb)


def one_per_laptop(ranked: list[Scored]) -> list[Scored]:
    """Keep the best-scoring listing of each laptop; order is preserved."""
    seen, out = set(), []
    for s in ranked:
        key = laptop_key(s.listing)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out


@dataclass(frozen=True)
class SearchResult:
    results: list[Scored]
    nothing_fits: bool
    # When nothing fits the budget: the cheapest listing that meets the specs,
    # regardless of budget. The advisor must present it as above budget.
    cheapest_meeting_specs: Optional[Scored]
    candidates_considered: int


def search(data: CatalogData, category: str, budget_rm: float,
           preference: Optional[str] = None) -> SearchResult:
    req = data.requirements[category]
    meeting = [x for x in data.listings.values() if passes_specs(x, req)]
    affordable = [x for x in meeting if x.price_rm <= budget_rm]
    if affordable:
        ranked = one_per_laptop(score_all(affordable, req, data.reviews, preference))
        return SearchResult(ranked[:TOP_N], False, None, len(affordable))
    cheapest = min(meeting, key=lambda x: (x.price_rm, x.id), default=None)
    scored_cheapest = score_all([cheapest], req, data.reviews, preference)[0] if cheapest else None
    return SearchResult([], True, scored_cheapest, 0)


def category_snapshot(data: CatalogData, category: str, limit: int = 3) -> list[dict]:
    """What students in this category report using: the most-reviewed models.

    Only for "pelajar [category] lain biasanya guna..." summaries. It is never
    attached to a specific listing.
    """
    groups: dict[str, list[Review]] = {}
    for r in data.reviews:
        if r.course_category == category:
            groups.setdefault(f'{r.laptop_brand} {r.laptop_model}', []).append(r)
    ranked = sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:limit]
    return [{'model': k, 'reviews': len(v), 'avgRating': round(sum(r.rating for r in v) / len(v), 1)}
            for k, v in ranked]
