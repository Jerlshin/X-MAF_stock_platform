"""
Deception lexicon — weighted phrase and word lists for all five linguistic axes.

This module is a pure-data layer.  It has zero ML or heavy dependencies;
every structure here is a Python literal or a compiled regex.

Porting notes from ``parsers/deception_rules.py``
---------------------------------------------------
The original ``CorporateDeceptionParser`` used 11 unweighted regex patterns and
a simple count-based risk band.  This module generalises that approach into four
distinct collections, each with an associated weight that reflects how diagnostic
the phrase is for executive evasion:

  - Weight ≥ 1.5  escalation phrases — high specificity, strong evasion signal
  - Weight  ~1.0  standard hedges — common uncertainty language
  - Weight ~0.8   approximators — softening / vagueness language
  - Weight ~0.6   plausibility shields — mild distancing

All multi-word phrases appear before single-word forms in ``HEDGE_LEXICON`` so
that the phrase-first scanning in :func:`count_hedge_weighted` prevents
double-counting (e.g. "clear visibility is challenging" is counted once as a
high-weight phrase, not re-counted via its component words).

Public API
----------
``HEDGE_LEXICON``          — List[(phrase, weight)]  for Axis 1 (HD)
``DEFLECTION_TEMPLATES``   — List[str]               for Axis 5 (NAR)
``NUMERIC_CONTENT_RE``     — re.Pattern              for NAR numeric check
``EPISTEMIC_MODALS``       — frozenset[str]           for Axis 2 (UM)
``WEAK_COMMITMENT_VERBS``  — frozenset[str]           for Axis 2 (UM)
``FIRST_PERSON_PRONOUNS``  — frozenset[str]           for Axis 3 (PD)
``DISTANCING_TERMS``       — frozenset[str]           for Axis 3 (PD)
``count_hedge_weighted``   — pure-python HD scorer
"""

from __future__ import annotations

import re
from typing import List, Tuple

# ===========================================================================
# Axis 1 — Hedge Lexicon: (phrase, weight)
# ===========================================================================
# Ordering rule: multi-word phrases first (longest → shortest), then unigrams.
# This prevents the phrase scanner from double-counting sub-components.

HEDGE_LEXICON: List[Tuple[str, float]] = [
    # ── Escalation: high-specificity evasion phrases (weight 1.5) ───────────
    ("clear visibility is challenging",     1.5),
    ("hard to quantify at this stage",      1.5),
    ("hard to say at this stage",           1.5),
    ("not in a position to quantify",       1.5),
    ("not in a position to comment",        1.5),
    ("we are not in a position to",         1.5),
    ("we're not in a position to",          1.5),
    ("hard to predict with precision",      1.5),
    ("there is a lot of noise",             1.5),
    ("inherently uncertain",                1.5),
    ("to the best of our knowledge",        1.5),
    ("well, what i can tell you is",        1.5),
    ("look, let me characterize it",        1.5),
    ("transitory headwinds",                1.5),
    ("microeconomic pressure",              1.5),
    ("we believe that eventually",          1.5),

    # ── Plausibility shields (weight 1.2) ───────────────────────────────────
    ("as far as we know",                   1.2),
    ("from our perspective",                1.2),
    ("in our view",                         1.2),
    ("as i understand it",                  1.2),
    ("as you know",                         1.2),
    ("it appears that",                     1.2),
    ("it seems that",                       1.2),
    ("it would appear",                     1.2),
    ("one could argue",                     1.2),
    ("there are indications",               1.2),

    # ── Standard uncertainty hedges (weight 1.0) ────────────────────────────
    ("hard to quantify",                    1.0),
    ("difficult to quantify",               1.0),
    ("difficult to predict",                1.0),
    ("hard to predict",                     1.0),
    ("uncertain at this point",             1.0),
    ("too early to say",                    1.0),
    ("too soon to say",                     1.0),
    ("it's premature to",                   1.0),
    ("it is premature to",                  1.0),
    ("subject to change",                   1.0),
    ("remains to be seen",                  1.0),
    ("wait and see",                        1.0),

    # ── Approximators (weight 0.8) ───────────────────────────────────────────
    ("more or less",                        0.8),
    ("in the ballpark of",                  0.8),
    ("on the order of",                     0.8),
    ("give or take",                        0.8),
    ("kind of",                             0.8),
    ("sort of",                             0.8),
    ("somewhere around",                    0.8),
    ("in the range of",                     0.8),
    ("approximately",                       0.8),
    ("roughly",                             0.8),
    ("somewhat",                            0.8),
    ("around",                              0.8),
    ("about",                               0.8),

    # ── Unigram epistemic hedges (weight 0.6) ────────────────────────────────
    # (lower weight — these appear in non-evasive contexts too)
    ("possibly",                            0.6),
    ("perhaps",                             0.6),
    ("potentially",                         0.6),
    ("presumably",                          0.6),
    ("uncertain",                           0.6),
    ("unclear",                             0.6),
    ("unsure",                              0.6),
    ("unlikely",                            0.5),
    ("conceivably",                         0.6),
]

# ===========================================================================
# Axis 5 — Deflection templates for Non-Answer Ratio (NAR)
# ===========================================================================
# An answer that (a) matches one of these templates AND (b) contains no
# numeric content is classified as a non-answer.

DEFLECTION_TEMPLATES: List[str] = [
    "we'll circle back",
    "we will circle back",
    "as i said earlier",
    "as i mentioned",
    "as we mentioned",
    "as i discussed",
    "hard to say at this stage",
    "as i stated",
    "let me get back to you",
    "we'll follow up",
    "we will follow up",
    "we'll take that offline",
    "take that offline",
    "we're not in a position to",
    "we are not in a position to",
    "i don't want to speculate",
    "i would not want to speculate",
    "it's too early to say",
    "it is too early to say",
    "too early to tell",
    "we'll have to see",
    "we will have to see",
    "we'll see how",
    "stay tuned",
    "next quarter",                 # "we'll share more next quarter"
    "in due course",
    "at this point in time",
    "we're monitoring closely",
    "we are monitoring closely",
    "we're watching it closely",
    "i think what i'd say is",
    "well what i can tell you is",
]

# Compiled deflection pattern for fast O(1) detection per answer
_DEFLECTION_RE = re.compile(
    "|".join(re.escape(t) for t in DEFLECTION_TEMPLATES),
    re.IGNORECASE,
)

# ===========================================================================
# Numeric content detection (used in NAR: absence of numbers = evasion signal)
# ===========================================================================

NUMERIC_CONTENT_RE = re.compile(
    r"""
    \d                                  # any digit
    | \$\s*\d                          # dollar amount
    | \d+\s*%                          # percentage
    | \d+\s*(?:million|billion|thousand|bps|basis points)
    | (?:first|second|third|fourth)\s+quarter
    | q[1-4]\b                         # Q1 / Q2 / Q3 / Q4
    | (?:fiscal|fy)\s*\d{2,4}          # FY2025
    | (?:year|quarter|half)[- ]over[- ](?:year|quarter|half)
    """,
    re.VERBOSE | re.IGNORECASE,
)

# ===========================================================================
# Axis 2 — Epistemic modals and weak-commitment verbs (for UM computation)
# ===========================================================================

EPISTEMIC_MODALS: frozenset[str] = frozenset({
    "may", "might", "could", "would",
    "possibly", "perhaps", "probably", "presumably",
    "conceivably", "potentially",
})

WEAK_COMMITMENT_VERBS: frozenset[str] = frozenset({
    "believe", "believes", "believed",
    "think", "thinks", "thought",
    "hope", "hopes", "hoped",
    "expect", "expects", "expected",
    "assume", "assumes", "assumed",
    "suppose", "supposes", "supposed",
    "feel", "feels", "felt",
    "seem", "seems", "seemed",
    "appear", "appears", "appeared",
    "suggest", "suggests", "suggested",
    "guess", "guesses", "guessed",
})

# ===========================================================================
# Axis 3 — Pronoun sets (for PD computation)
# ===========================================================================

FIRST_PERSON_PRONOUNS: frozenset[str] = frozenset({
    "i", "we", "me", "us", "my", "our",
    "myself", "ourselves", "mine", "ours",
})

DISTANCING_TERMS: frozenset[str] = frozenset({
    # Impersonal / third-person substitutes for "we"
    "it", "they", "them", "their", "theirs",
    "one",                        # "one might expect"
    "management",                 # "management believes"
    "the company",
    "the business",
    "the team",
    "the organization",
    "people",
    "everyone",
    "things",
    "you know",                   # filler distancing
})

# ===========================================================================
# Pure-Python Axis 1 scorer (no ML required)
# ===========================================================================

def count_hedge_weighted(text: str) -> float:
    """Return the total weighted hedge count for ``text`` (phrase-first scan).

    Matches multi-word phrases before single words so a phrase like
    "hard to quantify at this stage" contributes its weight (1.5) exactly
    once, not additionally via its component unigrams.

    Parameters
    ----------
    text:
        Raw or lightly-cleaned transcript text.

    Returns
    -------
    float
        Sum of (weight × occurrence_count) across all lexicon entries.
        Use :func:`~linguistic_features.compute_hd` to normalise per 1 000 words.
    """
    lower = text.lower()
    total = 0.0
    # Track character positions already consumed by multi-word matches to
    # avoid double-counting overlapping single-word components.
    consumed: set[int] = set()

    for phrase, weight in HEDGE_LEXICON:
        if " " in phrase:
            # Multi-word: find all non-overlapping occurrences
            start = 0
            while True:
                idx = lower.find(phrase, start)
                if idx == -1:
                    break
                span = set(range(idx, idx + len(phrase)))
                if not span & consumed:
                    total += weight
                    consumed |= span
                start = idx + 1
        else:
            # Single word: word-boundary regex, skip already-consumed positions
            for m in re.finditer(rf"\b{re.escape(phrase)}\b", lower):
                span = set(range(m.start(), m.end()))
                if not span & consumed:
                    total += weight
                    consumed |= span

    return total


def is_deflection(text: str) -> bool:
    """True if ``text`` contains at least one deflection template."""
    return bool(_DEFLECTION_RE.search(text))


def has_numeric_content(text: str) -> bool:
    """True if ``text`` contains any recognisable numeric or financial figure."""
    return bool(NUMERIC_CONTENT_RE.search(text))
