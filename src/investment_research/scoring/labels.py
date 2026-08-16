"""Published label vocabulary and the score-to-label mapping.

The label is scoring policy governed by `label-stability-v1`, but it lived in
`output/fundamental/ranked_view.py` — a 51-line "output formatter" — which the
combiner had to import to score anything. Scoring importing a presentation
module is forbidden dependency R5.

Note the release constraint: these labels are *not* permitted in public-facing
output. `docs/long_term_report_release_policy.md` requires neutral score bands
rather than BUY/HOLD/AVOID wording, and the report surfaces render bands. This
vocabulary remains the internal scoring vocabulary.
"""

from __future__ import annotations

RANK_LABELS = (
    (65.0, "STRONG BUY"),
    (50.0, "BUY"),
    (35.0, "HOLD"),
    (0.0, "AVOID"),
)


def assign_label(alpha_score: float) -> str:
    """Map a 0-100 alpha score onto the label vocabulary."""

    for threshold, label in RANK_LABELS:
        if alpha_score >= threshold:
            return label
    return "AVOID"


__all__ = ["RANK_LABELS", "assign_label"]
