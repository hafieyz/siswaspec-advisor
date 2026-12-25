"""Finding the laptops a student wants compared (site docs/specs/compare-in-chat.md).

The student names models ("Acer Swift", "Vivobook Go 14"); a name can match a
dozen listings or none. Which listing stands for a name is decided here, never
by the model, and only listings from the catalog can come out.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Optional

from . import ranking
from .catalog import CatalogData, Listing, Requirement
from .hardware import gpu_level

MAX_LAPTOPS = 3
MAX_NAME_CHARS = 80
# Words that say nothing about which laptop it is.
GENERIC = {'laptop', 'notebook', 'computer', 'komputer', 'riba', 'the', 'inch', 'inci', 'new', 'baru', 'model',
           'refurbished', 'second', 'hand', 'with', 'dan', 'and'}


def tokens(text: str) -> list[str]:
    """Words and numbers apart, so "Swift3" is "Swift 3", and "15" never
    matches inside "1215"."""
    return re.findall(r'[a-z]+|\d+', text.lower())


def _wanted(name: str) -> list[str]:
    return [t for t in tokens(name[:MAX_NAME_CHARS]) if t not in GENERIC]


def _complete(x: Listing) -> bool:
    return x.usable and x.storage_gb is not None


def _matches(want: list[str], pool: list[Listing]) -> list[Listing]:
    if not any(t.isalpha() and len(t) >= 2 for t in want):
        return []
    need = set(want)
    return [x for x in pool if need <= set(tokens(f'{x.display_name or ""} {x.name}'))]


@dataclass(frozen=True)
class Found:
    asked: Optional[str]       # the name the student gave; None for an id
    listing: Optional[Listing]
    others: int = 0            # other laptops the name also matches
    substitute: Optional[Listing] = None
    incomplete: bool = False   # listed, but without the RAM, CPU or storage to compare


def _best(pool: list[Listing], data: CatalogData, req: Optional[Requirement],
          budget: Optional[float]) -> Optional[Listing]:
    """The version that suits the student; with no course, the cheapest."""
    if not pool:
        return None
    cheapest = lambda xs: min(xs, key=lambda x: (x.price_rm, x.id))  # noqa: E731
    fits = [x for x in pool if ranking.passes_specs(x, req)] if req else []
    within = [x for x in (fits if req else pool) if budget is None or x.price_rm <= budget]
    if req and within and budget is not None:
        return ranking.score_all(within, req, data.reviews, None)[0].listing
    return cheapest(within or fits or pool)


def _similar(want: list[str], pool: list[Listing], like: list[Listing], data: CatalogData,
             req: Optional[Requirement], budget: Optional[float]) -> Optional[Listing]:
    """A stand-in for a laptop we don't list: the same line when we have it
    ("MacBook Air M9" -> a MacBook Air), else the nearest in price and kind to
    the laptop it is compared with."""
    for n in range(len(want) - 1, 1, -1):
        same_line = _matches(want[:n], pool)
        if same_line:
            return _best(same_line, data, req, budget)
    if not like:
        return None
    ref = like[0]
    known = [x for x in pool if ranking.known_brand(x) and bool(x.gpu) == bool(ref.gpu)]
    if req:
        known = [x for x in known if ranking.passes_specs(x, req)] or known
    if budget is not None:
        known = [x for x in known if x.price_rm <= budget] or known
    return min(known, key=lambda x: (abs(x.price_rm - ref.price_rm), x.id), default=None)


def find(data: CatalogData, names: list[str], ids: list[str], req: Optional[Requirement],
         budget: Optional[float]) -> list[Found]:
    taken: set[tuple] = set()

    def pool() -> list[Listing]:
        return [x for x in data.listings.values() if _complete(x) and ranking.laptop_key(x) not in taken]

    out: list[Found] = []
    for lid in ids:
        x = data.listings.get(lid)
        if x and x.usable and ranking.laptop_key(x) not in taken:
            taken.add(ranking.laptop_key(x))
            out.append(Found(None, x))
    missing: list[int] = []
    for name in names[:MAX_LAPTOPS - len(out)]:
        hits = _matches(_wanted(name), pool())
        best = _best(hits, data, req, budget)
        if best:
            taken.add(ranking.laptop_key(best))
            others = {ranking.laptop_key(x) for x in hits} - {ranking.laptop_key(best)}
            out.append(Found(name, best, len(others)))
        else:
            missing.append(len(out))
            listed = _matches(_wanted(name), [x for x in data.listings.values() if not _complete(x)])
            out.append(Found(name, None, incomplete=bool(listed)))
    # Stand-ins last, once every laptop that was really found is known.
    like = [f.listing for f in out if f.listing]
    for i in missing:
        sub = _similar(_wanted(out[i].asked), pool(), like, data, req, budget)
        if sub:
            taken.add(ranking.laptop_key(sub))
            out[i] = replace(out[i], substitute=sub)
    return out


def levels(x: Listing) -> dict:
    """CPU and GPU levels (advisor/hardware.py) for the card's "faster" and
    "stronger" marks. None: not known, so the site marks nothing. No discrete
    GPU is level 0, but Apple's own is not comparable on this scale."""
    gpu = gpu_level(x.gpu) if x.gpu else (None if x.apple_silicon else 0)
    return {'cpu': ranking.effective_cpu_level(x), 'gpu': gpu}
