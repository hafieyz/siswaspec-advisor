"""Hard filters, scoring and review matching (spec Q16, Q17, Q26).

Everything that protects the student is enforced HERE, in code, never only in
the prompt:
  - nothing over budget (budget is a hard filter, the same rule as Quick Match)
  - nothing below the category minimum
  - nothing on an OS the course software can't run (Chromebooks out for
    Windows-only courses)
  - nothing without extracted RAM and CPU

The affiliate commission rate is not part of Listing at all, so it cannot leak
into ranking by accident.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Optional

from .catalog import CatalogData, Listing, Requirement, Review

TOP_N = 3

WEIGHTS = {'headroom': 40, 'value': 30, 'shopee': 15, 'reviews': 15}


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
        return True
    return listing.apple_silicon and 'macos' in req.supported_os


def passes_specs(listing: Listing, req: Requirement) -> bool:
    """Everything except budget. Unknown values fail: we never assume."""
    return (listing.usable
            and listing.ram_gb >= req.min_ram_gb
            and listing.storage_gb is not None and listing.storage_gb >= req.min_storage_gb
            and listing.os is not None and listing.os in req.supported_os
            and meets_gpu(listing, req))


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


def _headroom(listing: Listing, req: Requirement, preference: Optional[str]) -> float:
    ram = min(listing.ram_gb / req.min_ram_gb, 2.0) - 1.0
    storage = min(listing.storage_gb / req.min_storage_gb, 2.0) - 1.0
    gpu = 1.0 if (listing.gpu or listing.apple_silicon) else 0.0
    gpu_weight = 0.35 if preference == 'performance' else 0.15
    return (1 - gpu_weight) * (0.7 * ram + 0.3 * storage) + gpu_weight * gpu


def _spec_points(listing: Listing) -> float:
    return listing.ram_gb + listing.storage_gb / 64 + (8 if listing.gpu or listing.apple_silicon else 0)


def _shopee(listing: Listing) -> float:
    rating = (listing.rating_star or 0) / 5
    sold = min(math.log10((listing.sold or 0) + 1) / 4, 1.0)
    return 0.6 * rating + 0.4 * sold


def score_all(candidates: list[Listing], req: Requirement, reviews: list[Review],
              preference: Optional[str]) -> list[Scored]:
    if not candidates:
        return []
    best_value = max(_spec_points(c) / c.price_rm for c in candidates)
    out = []
    for c in candidates:
        matched = matching_reviews(c, reviews)
        parts = {
            'headroom': WEIGHTS['headroom'] * _headroom(c, req, preference),
            'value': WEIGHTS['value'] * (_spec_points(c) / c.price_rm) / best_value,
            'shopee': WEIGHTS['shopee'] * _shopee(c),
            'reviews': WEIGHTS['reviews'] * (sum(r.rating for r in matched) / (5 * len(matched)) if matched else 0),
        }
        parts = {k: round(v, 1) for k, v in parts.items()}
        out.append(Scored(c, round(sum(parts.values()), 1), parts, matched))
    out.sort(key=lambda s: (-s.score, s.listing.price_rm, s.listing.id))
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
        ranked = score_all(affordable, req, data.reviews, preference)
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
