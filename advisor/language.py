"""Which language the student is writing in: 'ms', 'en' or 'unclear'.

A small word-count heuristic, deliberately simple and deterministic. It is used
twice: the agent tells the model which language to reply in (the model drifts
to Malay otherwise, because course notes and reviews it reads are in Malay),
and the evals check the reply against the student's language.
"""
from __future__ import annotations

import re

MS = frozenset({
    'yang', 'untuk', 'anda', 'boleh', 'dengan', 'ini', 'itu', 'saya', 'tak', 'tidak', 'bajet', 'kursus',
    'dan', 'adalah', 'lebih', 'sesuai', 'cadangan', 'jika', 'kalau', 'perlu', 'atau', 'mana', 'awak', 'kerana',
    'kenapa', 'apa', 'nak', 'je', 'sahaja', 'bagus', 'guna', 'murah', 'bawah', 'lagi', 'tu', 'ke', 'ada',
    'macam', 'berapa', 'pelajar', 'ambil', 'kena', 'tahu', 'baru', 'sangat', 'juga', 'aku', 'tolong',
})
EN = frozenset({
    'the', 'and', 'for', 'you', 'with', 'this', 'your', 'budget', 'is', 'are', 'would', 'should', 'which',
    'that', 'it', 'can', 'if', 'or', 'need', 'recommend', 'because', 'what', 'why', 'how', 'anything',
    'cheaper', 'under', 'want', 'my', 'i', "i'm", 'me', 'get', 'buy', 'good', 'student', 'mostly', 'really',
    'just', 'any', 'do', 'does', 'better', 'than', 'about', 'there', 'they', 'will', 'some', 'not', 'use',
})


def detect(text: str) -> str:
    words = re.findall(r"[a-zA-Z']+", (text or '').lower())
    ms, en = sum(w in MS for w in words), sum(w in EN for w in words)
    if ms == en:
        return 'unclear'
    return 'ms' if ms > en else 'en'


def student_language(user_texts: list[str]) -> str:
    """Latest clear language across the student's messages, newest first."""
    for text in reversed(user_texts):
        lang = detect(text)
        if lang != 'unclear':
            return lang
    return 'unclear'


def page_language(forwarded_props) -> str | None:
    """The site page's language ('ms' or 'en') sent as forwardedProps.lang.

    Only a tie-breaker: used when the student's own messages are unclear
    ("4k CS", "Hi"). Anything else the browser sends is ignored.
    """
    lang = forwarded_props.get('lang') if isinstance(forwarded_props, dict) else None
    return lang if lang in ('ms', 'en') else None


REPLY_NOTE = {
    'en': ("The student is writing in English. Reply in English only, including the one-line reasons "
           "in show_laptops, even though course notes, reviews and listing titles are in Malay."),
    'ms': ("Pelajar menulis dalam Bahasa Melayu. Balas dalam Bahasa Melayu sahaja, termasuk sebab "
           "satu baris dalam show_laptops."),
}
