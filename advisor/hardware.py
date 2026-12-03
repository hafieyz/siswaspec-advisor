"""Rough CPU and GPU levels from the free-text strings spec extraction produces.

Spec extraction reads Shopee titles, so the strings are messy: "i7-13620H",
"Core i5", "i5 8th Gen", "Ryzen AI 9 HX370", "NVIDIA (unspecified)". These
functions turn them into coarse levels the ranking can compare. They are
deliberately coarse: the point is to stop a Celeron or an MX330 being
recommended for Revit, not to benchmark chips.

None means "can't tell from the string". The ranking treats None as unknown,
never as good: an unknown part never gets headroom credit.

CPU levels
  0  entry        Celeron, Pentium, Atom, Intel N-series, Y-series, Athlon,
                  Ryzen 3, Intel i3 before 12th gen, any Intel Core before 8th gen
  1  basic        8th-10th gen i5/i7 U-series, 12th gen+ i3, older Ryzen 5/7 U
  2  capable      11th gen+ i5/i7 U/P, Core Ultra / Core 5/7 U and V, Ryzen 5/7
                  5000+ U, Snapdragon X, Apple M1, older (8th-10th gen) H-series
                  including i9
  3  performance  11th gen+ H/HX and i9, Core Ultra / Core 5/7/9 H and HX, Apple M2+,
                  Ryzen 5/7/9 H/HS/HX, Ryzen AI 7/9, Ryzen AI MAX

GPU levels (only for discrete GPUs; integrated graphics have no string)
  0  weak         MX-series, GT and 900-series and older mobile chips, Quadro K
  1  entry        GTX 1050/1650, RTX 2050, RTX 3050, Radeon RX 5000M; about 4GB VRAM
  2  strong       RTX 2060+ / 3060+ / 4050+ / 5050+, Radeon RX 6000M+
"""
from __future__ import annotations

import re
from typing import Optional

CPU_LEVEL_NAMES = ('entry', 'basic', 'capable', 'performance')
GPU_LEVEL_NAMES = ('weak', 'entry', 'strong')


def _clean(text: str) -> str:
    return re.sub(r'\s+', ' ', text.lower().replace('-', ' ')).strip()


def cpu_level(cpu: Optional[str]) -> Optional[int]:
    if not cpu or not cpu.strip():
        return None
    s = _clean(cpu)

    # Entry-class names, whatever else the string says.
    if re.search(r'\b(celeron|pentium|atom|athlon)\b', s) or re.search(r'\bn(4\d{3}|5\d{3}|6\d{3}|\d{2,3})\b', s):
        return 0

    # Apple silicon: M1 is roughly a modern U-series; M2 and later match H-class.
    m = re.search(r'\b(?:apple )?m([1-9])\b', s)
    if m and ('apple' in s or s.startswith('m')):
        return 2 if m.group(1) == '1' else 3

    # Phone chips that turn up in titles are not laptop CPUs.
    if 'snapdragon 8' in s:
        return None
    if 'snapdragon x' in s:
        return 2

    # AMD
    if re.search(r'\bryzen ai max\b', s):
        return 3
    if re.search(r'\bryzen ai\b|\bai [79]\b', s):
        return 3
    m = re.search(r'\b(?:ryzen|r)\s?([3579])\b(?:\s?pro)?(?:\s(\d{4})([a-z]*))?', s)
    if m or 'ryzen' in s or re.search(r'\bamd \d{4}u\b', s):
        if re.search(r'\bamd 3500u\b', s):
            return 0
        tier = int(m.group(1)) if m else None
        model, suffix = (m.group(2), m.group(3)) if m else (None, None)
        if not model:
            # "Ryzen 7 H 260", "R7 H 260", "Ryzen 7 170": newer naming, H-class
            if re.search(r'\bh\s?\d{3}\b', s):
                return 3
            if tier == 3:
                return 0
            if tier == 9:
                return 3
            series = re.search(r'\b(\d)000\b', s)
            if series:
                gen = int(series.group(1))
                if 'h' in s.split(series.group(0))[-1][:3]:
                    return 3
                return 2 if gen >= 5 else 1
            return None
        gen = int(model[0])
        if tier == 3:
            return 0
        if suffix.startswith('h'):          # H, HS, HX
            return 3
        if suffix.startswith('u'):
            return 2 if gen >= 5 else 1
        return 2 if gen >= 5 else 1

    # Intel Core Ultra and the new "Core 5/7 210H" naming
    m = re.search(r'\b(?:core )?ultra (?:x)?([579])\b(?:\s?(\d{3})([a-z]*))?', s) or \
        re.search(r'\bcore (?:x)?([579]) (\d{3})([a-z]*)', s)
    if m:
        suffix = m.group(3) or ''
        if not m.group(2):
            return 2                        # "Ultra 7", "Core 5": newer than any i-series
        return 3 if suffix.startswith('h') else 2
    if re.search(r'\bcore ([579])\b$', s):
        return 2

    # Intel Core i3/i5/i7/i9
    m = re.search(r'\bi([3579])\b', s)
    if not m:
        return None
    family = int(m.group(1))
    gen, suffix = _intel_gen(s)

    if family == 9:
        # Every i9 is an 8th gen+ H/HX/K part: "capable" at worst, and
        # "performance" from 11th gen on.
        return 3 if gen is not None and gen >= 11 else 2
    if gen is None:
        return None                         # "i7", "Core i5": could be 3rd gen or 13th
    if suffix == 'y':
        return 0
    if gen < 8:
        return 0
    if family == 3:
        return 1 if gen >= 12 else 0
    is_h = suffix.startswith('h')
    if gen >= 11:
        return 3 if is_h else 2
    return 2 if is_h else 1


def _intel_gen(s: str) -> tuple[Optional[int], str]:
    """(generation, suffix) from strings like "i7 13620h", "i5 8th gen", "i5 10th"."""
    m = re.search(r'\bi[3579] (\d{1,2})(?:th|st|nd|rd)\b', s) or re.search(r'\b(\d{1,2})(?:th|st|nd|rd) gen\b', s)
    if m:
        return int(m.group(1)), ''
    m = re.search(r'\bi[3579] (\d{3,5})([a-z][a-z0-9]*)?\b', s)
    if not m:
        m10 = re.search(r'\bi[3579] (\d{2})\b', s)        # "i3-10"
        return (int(m10.group(1)), '') if m10 else (None, '')
    digits, suffix = m.group(1), m.group(2) or ''
    if len(digits) == 3:                     # "i3-100U": a typo, can't tell
        return None, suffix
    if digits[0] == '1':                     # 10th gen+: i5-1035G1, i7-1355U, i7-13620H
        return int(digits[:2]), suffix
    return int(digits[0]), suffix            # i7-8500Y, i7-9750H, i5-7300U


def gpu_level(gpu: Optional[str]) -> Optional[int]:
    if not gpu or not gpu.strip():
        return None
    s = _clean(gpu)
    if 'unspecified' in s or s in ('nvidia', 'nvidia quadro', 'amd', 'radeon'):
        return None
    if re.search(r'\bmx\s?\d{3}\b', s) or re.search(r'\bgt\s?\d{3}', s) or 'quadro k' in s:
        return 0
    if re.search(r'\b9[2-6]0m?\b', s) or re.search(r'\bgtx\s?[89]\d{2}m?\b', s) or 'geforce 920' in s:
        return 0
    m = re.search(r'\brtx\s?(\d{4})', s)
    if m:
        model = int(m.group(1))
        if model in (2050, 3050):
            return 1
        return 2
    if re.search(r'\bgtx\s?(1050|1060|1650|1660)', s):
        return 2 if re.search(r'\bgtx\s?(1060|1660)', s) else 1
    m = re.search(r'\brx\s?(\d{4})m?\b', s)
    if m:
        return 2 if int(m.group(1)) >= 6000 else 1
    if re.search(r'\brx\s?5000m\b', s):
        return 1
    return None
