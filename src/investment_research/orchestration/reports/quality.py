"""Automated quality checks for retail report prose."""

from __future__ import annotations

import re


INTERNAL_TOKEN_PATTERNS = (
    re.compile(r"\b[a-z][a-z0-9_]*=[^\s,;]+"),
    re.compile(r"\b(?:RISK_OFF|RISK_ON|HIGH_VOL|LOW_VOL|NORMAL_VOL)\b"),
    re.compile(r"\b(?:fundamental_base|sentiment_adjustment|regime_adjustment|ownership_adjustment)\b"),
    re.compile(r"\bquarantined:[a-z0-9_:-]+\b"),
)


def find_internal_tokens(text: str) -> list[str]:
    matches: list[str] = []
    for pattern in INTERNAL_TOKEN_PATTERNS:
        matches.extend(match.group(0) for match in pattern.finditer(text))
    return sorted(set(matches))


def _syllables(word: str) -> int:
    cleaned = re.sub(r"[^a-z]", "", word.lower())
    if not cleaned:
        return 0
    groups = re.findall(r"[aeiouy]+", cleaned)
    count = len(groups)
    if cleaned.endswith("e") and not cleaned.endswith(("le", "ye")) and count > 1:
        count -= 1
    return max(1, count)


def flesch_reading_ease(text: str) -> float:
    sentences = [item for item in re.split(r"[.!?]+", text) if item.strip()]
    words = re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", text)
    if not sentences or not words:
        return 0.0
    syllables = sum(_syllables(word) for word in words)
    return (
        206.835
        - 1.015 * (len(words) / len(sentences))
        - 84.6 * (syllables / len(words))
    )

