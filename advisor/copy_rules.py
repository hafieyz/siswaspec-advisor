"""House style for text students read: the reply and each card's reason
(owner, 2026-12-05).

- No dashes: an em dash, an en dash, or a hyphen used as one (" - "). Use a
  comma, colon or full stop. Hyphenated words (betul-betul, i5-1334U) are fine.
- Prices in the site's card format: "RM 3,999" (a space, thousands commas,
  optional cents as ".00").

The prompt asks for this and the eval fails on a miss (evals/run_evals.py).
Nothing rewrites the model's text.
"""
from __future__ import annotations

import re

DASHES = (('—', 'dash "—"'), ('–', 'dash "–"'), (' - ', 'dash " - "'))
# "RM" then a number-ish run, with or without the space: everything a price
# can look like, so the strict pattern below decides what is right.
# A trailing "k" counts only when it ends the word ("RM4k"), not when it
# starts the next one ("RM 7,000.Kalau", a missing space after a full stop).
PRICE = re.compile(r'\bRM ?\d[\d,.]*(?:[kK]\b)?')
GOOD_PRICE = re.compile(r'RM \d{1,3}(?:,\d{3})*(?:\.\d{2})?')


def copy_problems(text: str) -> list[str]:
    """What breaks the house style, in order found; [] when clean."""
    problems = [label for mark, label in DASHES if mark in (text or '')]
    for m in PRICE.finditer(text or ''):
        price = m.group(0).rstrip('.,')
        if not GOOD_PRICE.fullmatch(price):
            problems.append(f'price "{price}"')
    return problems
