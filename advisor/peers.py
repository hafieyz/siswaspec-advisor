"""Peer summary (site docs/specs/peer-summary.md).

Students type their course as free text. Here those names are cleaned so
variants group together ("Science in Culinary Arts Management" and "Culinary
Arts Management"), and the groups are counted. The model decides which group,
if any, is the student's own course; every number the site shows comes from
this module, never from model text.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Optional

from .catalog import CatalogData, Review

# Removed anywhere in the name.
_NOISE = re.compile(r'\b(dengan kepujian|with honou?rs|hons)\b')
# Removed from the front, repeatedly, longest first.
_PREFIXES = ('ijazah sarjana muda', 'sarjana muda', 'bachelors of', 'bachelor of', 'bachelor',
             'degree in', 'diploma in', 'diploma', 'science in', 'sains', 'of', 'in')
MAX_GROUPS = 20
MAX_REVIEWS = 8
MAX_LAPTOPS = 3


def clean_course(name: str) -> str:
    s = _NOISE.sub(' ', (name or '').lower())
    s = ' '.join(re.sub(r'[^\w\s]', ' ', s).split())
    changed = True
    while changed:
        changed = False
        for p in _PREFIXES:
            if s == p:
                return s
            if s.startswith(p + ' '):
                s = s[len(p) + 1:]
                changed = True
                break
    return s


def _in_category(data: CatalogData, category: str) -> list[Review]:
    return [r for r in data.reviews if r.course_category == category]


def course_groups(data: CatalogData, category: str) -> list[dict]:
    """Course groups in a category, most students first."""
    by_key: dict[str, list[Review]] = {}
    for r in _in_category(data, category):
        key = clean_course(r.course)
        if key:
            by_key.setdefault(key, []).append(r)
    out = []
    for key, rs in by_key.items():
        names = Counter(r.course.strip() for r in rs)
        # The most common spelling; on a tie, the shortest reads best in the strip.
        label = min(names, key=lambda n: (-names[n], len(n), n))
        out.append({'key': key, 'label': label, 'students': len(rs), 'searchTerms': sorted(names)})
    out.sort(key=lambda g: (-g['students'], g['key']))
    return out[:MAX_GROUPS]


def likely_matches(student_course: str, groups: list[dict]) -> list[str]:
    """Groups whose cleaned name equals the student's, or contains all of its
    words (two or more). One shared word ("management") is not enough. A hint
    for the model, which makes the final call."""
    mine = clean_course(student_course)
    words = set(mine.split())
    out = []
    for g in groups:
        theirs = set(g['key'].split())
        if g['key'] == mine or (len(words) >= 2 and (words <= theirs or (len(theirs) >= 2 and theirs <= words))):
            out.append(g['key'])
    return out


def group_reviews(data: CatalogData, category: str, key: Optional[str]) -> list[Review]:
    rs = _in_category(data, category)
    return [r for r in rs if clean_course(r.course) == key] if key else rs


def summary(reviews: list[Review]) -> dict:
    """What a peer group uses and says. With one student per laptop there is
    a rating, not an average (spec rule 12)."""
    by_model: dict[str, list[Review]] = {}
    for r in reviews:
        by_model.setdefault(f'{r.laptop_brand} {r.laptop_model}'.strip(), []).append(r)
    laptops = []
    for model, rs in sorted(by_model.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:MAX_LAPTOPS]:
        row = {'model': model, 'students': len(rs)}
        if len(rs) == 1:
            row['rating'] = rs[0].rating
        else:
            row['avgRating'] = round(sum(r.rating for r in rs) / len(rs), 1)
        prices = [r.price_rm for r in rs if r.price_rm]
        row['priceRm'] = round(sum(prices) / len(prices)) if prices else None
        laptops.append(row)
    return {
        'students': len(reviews),
        'laptops': laptops,
        'reviews': [{'model': f'{r.laptop_brand} {r.laptop_model}'.strip(), 'rating': r.rating,
                     'university': r.university, 'text': r.review_text}
                    for r in reviews[:MAX_REVIEWS] if r.review_text],
    }


def for_course(data: CatalogData, category: str, student_course: str) -> dict:
    """The peers part of get_course_requirements."""
    groups = course_groups(data, category)
    likely = likely_matches(student_course, groups) if student_course else []
    return {
        'courseGroups': [{'key': g['key'], 'label': g['label'], 'students': g['students']} for g in groups],
        'likelyMatches': likely,
        'sameCourse': {k: summary(group_reviews(data, category, k)) for k in likely},
        'category': summary(_in_category(data, category)),
    }


def strip(data: CatalogData, category: str, key: Optional[str]) -> Optional[dict]:
    """The site's strip payload, or None when `key` is not a group in the
    category. scope 'none' means nobody in the category has shared yet."""
    if key:
        g = next((g for g in course_groups(data, category) if g['key'] == key), None)
        if not g:
            return None
        return {'scope': 'course', 'category': category, 'label': g['label'], 'students': g['students'],
                'searchTerms': g['searchTerms']}
    n = len(_in_category(data, category))
    if not n:
        return {'scope': 'none', 'category': category}
    return {'scope': 'category', 'category': category, 'label': category, 'students': n, 'searchTerms': []}


def badge(matched: list[Review], category: str, key: Optional[str], label: Optional[str]) -> Optional[dict]:
    """A card's peer badge: students in the course group who reviewed this
    laptop, else students in the category, else none."""
    in_cat = [r for r in matched if r.course_category == category]
    if key:
        same = [r for r in in_cat if clean_course(r.course) == key]
        if same:
            return {'scope': 'course', 'label': label, 'students': len(same)}
    if in_cat:
        return {'scope': 'category', 'label': category, 'students': len(in_cat)}
    return None
