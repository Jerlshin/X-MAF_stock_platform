"""Idempotent, evidence-aware publication-label stability policy."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from investment_research.orchestration.combiner.schemas import (
    RecommendationRunDiff,
    ScoreContribution,
)
from investment_research.orchestration.run_manifest import LABEL_POLICY_VERSION
from investment_research.paths import RUNTIME_LABEL_HISTORY_PATH


LABEL_ORDER = ("AVOID", "HOLD", "BUY", "STRONG BUY")
LABEL_THRESHOLDS = {"HOLD": 35.0, "BUY": 50.0, "STRONG BUY": 65.0}

# Calibrated to exceed the largest same-day score change (1.25 points) in the
# available 2026-07-24 prototype artifacts. Recalibrate when a larger panel is
# accumulated; it is deliberately not copied from credit-rating research.
DEFAULT_BAND_HALF_WIDTH = 1.5
DEFAULT_MIN_DISTINCT_OBSERVATIONS = 2
CALIBRATION_BASIS = "prototype same-day artifacts through 2026-07-24"
MATERIAL_EVENT_TYPES = {
    "earnings_filing",
    "corporate_action",
    "regulatory_filing",
    "extraordinary_price_move",
}


SCHEMA = """
CREATE TABLE IF NOT EXISTS label_state (
    ticker TEXT NOT NULL,
    horizon TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    current_label TEXT NOT NULL,
    pending_label TEXT,
    pending_count INTEGER NOT NULL DEFAULT 0,
    pending_observation_date TEXT,
    last_evidence_digest TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (ticker, horizon, policy_version)
);

CREATE TABLE IF NOT EXISTS label_observations (
    ticker TEXT NOT NULL,
    horizon TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    observation_date TEXT NOT NULL,
    evidence_digest TEXT NOT NULL,
    raw_score REAL NOT NULL,
    raw_label TEXT NOT NULL,
    published_label TEXT NOT NULL,
    component_hashes_json TEXT NOT NULL,
    contributions_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (ticker, horizon, policy_version, evidence_digest)
);

CREATE INDEX IF NOT EXISTS idx_label_observation_order
ON label_observations(ticker, horizon, policy_version, created_at DESC);
"""


@dataclass(frozen=True)
class LabelPolicyResult:
    published_label: str
    reason: str
    run_diff: RecommendationRunDiff | None = None


def calibrate_band_half_width(
    absolute_score_deltas: list[float],
    *,
    quantile: float = 0.95,
    safety_margin: float = 0.25,
    minimum: float = 0.5,
) -> float:
    """Calibrate a transparent band from measured same-evidence score noise."""

    values = sorted(
        abs(float(value))
        for value in absolute_score_deltas
        if float(value) == float(value)
    )
    if not values:
        raise ValueError("at least one finite score delta is required")
    q = min(1.0, max(0.0, float(quantile)))
    index = min(len(values) - 1, max(0, round(q * (len(values) - 1))))
    return round(max(float(minimum), values[index] + float(safety_margin)), 6)


class LabelPolicyStore:
    def __init__(self, path: str | Path = RUNTIME_LABEL_HISTORY_PATH) -> None:
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            connection.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    @staticmethod
    def _beyond_band(
        current_label: str,
        candidate_label: str,
        score: float,
        band_half_width: float,
    ) -> bool:
        current_index = LABEL_ORDER.index(current_label)
        candidate_index = LABEL_ORDER.index(candidate_label)
        if candidate_index > current_index:
            boundary = LABEL_THRESHOLDS[candidate_label]
            return score >= boundary + band_half_width
        boundary = LABEL_THRESHOLDS[current_label]
        return score <= boundary - band_half_width

    @staticmethod
    def _contribution_payload(
        contributions: list[ScoreContribution] | list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        rows = []
        for contribution in contributions:
            if hasattr(contribution, "model_dump"):
                rows.append(contribution.model_dump(mode="json"))
            else:
                rows.append(dict(contribution))
        return rows

    def _previous_observation(
        self,
        connection: sqlite3.Connection,
        *,
        ticker: str,
        horizon: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT * FROM label_observations
            WHERE ticker = ? AND horizon = ? AND policy_version = ?
            ORDER BY created_at DESC, observation_date DESC
            LIMIT 1
            """,
            (ticker, horizon, LABEL_POLICY_VERSION),
        ).fetchone()

    @staticmethod
    def _build_diff(
        previous: sqlite3.Row | None,
        *,
        evidence_digest: str,
        raw_score: float,
        raw_label: str,
        published_label: str,
        component_hashes: dict[str, str],
        contributions: list[dict[str, Any]],
    ) -> RecommendationRunDiff | None:
        if previous is None:
            return None
        previous_hashes = json.loads(previous["component_hashes_json"])
        previous_contributions = {
            str(item.get("key")): float(item.get("points", 0.0))
            for item in json.loads(previous["contributions_json"])
        }
        current_contributions = {
            str(item.get("key")): float(item.get("points", 0.0))
            for item in contributions
        }
        contribution_deltas = {
            key: round(
                current_contributions.get(key, 0.0)
                - previous_contributions.get(key, 0.0),
                12,
            )
            for key in sorted(set(previous_contributions) | set(current_contributions))
            if abs(
                current_contributions.get(key, 0.0)
                - previous_contributions.get(key, 0.0)
            )
            > 1e-12
        }
        changed_inputs = [
            key
            for key in sorted(set(previous_hashes) | set(component_hashes))
            if previous_hashes.get(key) != component_hashes.get(key)
        ]
        return RecommendationRunDiff(
            previous_evidence_digest=str(previous["evidence_digest"]),
            current_evidence_digest=evidence_digest,
            score_delta=round(raw_score - float(previous["raw_score"]), 12),
            raw_label_changed=str(previous["raw_label"]) != raw_label,
            published_label_changed=(
                str(previous["published_label"]) != published_label
            ),
            contribution_deltas=contribution_deltas,
            changed_inputs=changed_inputs,
        )

    def apply(
        self,
        *,
        ticker: str,
        horizon: str,
        observation_date: str,
        evidence_digest: str,
        raw_score: float,
        raw_label: str,
        component_hashes: dict[str, str],
        contributions: list[ScoreContribution] | list[dict[str, Any]],
        material_event: str | None = None,
        band_half_width: float = DEFAULT_BAND_HALF_WIDTH,
        min_distinct_observations: int = DEFAULT_MIN_DISTINCT_OBSERVATIONS,
    ) -> LabelPolicyResult:
        if material_event is not None and material_event not in MATERIAL_EVENT_TYPES:
            raise ValueError(
                f"unknown material event {material_event!r}; "
                f"expected one of {sorted(MATERIAL_EVENT_TYPES)}"
            )
        if raw_label not in LABEL_ORDER:
            return LabelPolicyResult(
                published_label=raw_label,
                reason="Label stability is not applied to policy-only labels.",
            )
        contribution_rows = self._contribution_payload(contributions)
        now = self._now()
        with self._connect() as connection:
            previous_observation = self._previous_observation(
                connection,
                ticker=ticker,
                horizon=horizon,
            )
            state = connection.execute(
                """
                SELECT * FROM label_state
                WHERE ticker = ? AND horizon = ? AND policy_version = ?
                """,
                (ticker, horizon, LABEL_POLICY_VERSION),
            ).fetchone()
            seen_digest = connection.execute(
                """
                SELECT 1 FROM label_observations
                WHERE ticker = ? AND horizon = ? AND policy_version = ?
                  AND evidence_digest = ?
                """,
                (ticker, horizon, LABEL_POLICY_VERSION, evidence_digest),
            ).fetchone()

            if state is not None and seen_digest is not None:
                published = str(state["current_label"])
                diff = self._build_diff(
                    previous_observation,
                    evidence_digest=evidence_digest,
                    raw_score=raw_score,
                    raw_label=raw_label,
                    published_label=published,
                    component_hashes=component_hashes,
                    contributions=contribution_rows,
                )
                return LabelPolicyResult(
                    published_label=published,
                    reason="Duplicate evidence digest; dwell state was not advanced.",
                    run_diff=diff,
                )

            if state is None:
                published = raw_label
                pending_label = None
                pending_count = 0
                pending_date = None
                reason = "Initial distinct evidence observation."
            else:
                current = str(state["current_label"])
                pending_label = state["pending_label"]
                pending_count = int(state["pending_count"])
                pending_date = state["pending_observation_date"]
                published = current
                if material_event:
                    published = raw_label
                    pending_label = None
                    pending_count = 0
                    pending_date = None
                    reason = f"Material-event bypass: {material_event}."
                elif raw_label == current:
                    pending_label = None
                    pending_count = 0
                    pending_date = None
                    reason = "Raw label agrees with the published label."
                elif not self._beyond_band(
                    current,
                    raw_label,
                    raw_score,
                    band_half_width,
                ):
                    pending_label = None
                    pending_count = 0
                    pending_date = None
                    reason = (
                        f"Raw label held inside the {band_half_width:.2f}-point "
                        "empirical stability band."
                    )
                else:
                    if pending_label != raw_label:
                        pending_label = raw_label
                        pending_count = 1
                        pending_date = observation_date
                    elif pending_date != observation_date:
                        pending_count += 1
                        pending_date = observation_date
                    if pending_count >= max(1, min_distinct_observations):
                        published = raw_label
                        pending_label = None
                        pending_count = 0
                        pending_date = None
                        reason = (
                            "Published after the required distinct observations "
                            "beyond the empirical band."
                        )
                    else:
                        reason = (
                            f"Awaiting distinct observation "
                            f"{pending_count + 1}/{min_distinct_observations} "
                            "beyond the empirical band."
                        )

            connection.execute(
                """
                INSERT INTO label_state(
                    ticker, horizon, policy_version, current_label,
                    pending_label, pending_count, pending_observation_date,
                    last_evidence_digest, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker, horizon, policy_version) DO UPDATE SET
                    current_label = excluded.current_label,
                    pending_label = excluded.pending_label,
                    pending_count = excluded.pending_count,
                    pending_observation_date = excluded.pending_observation_date,
                    last_evidence_digest = excluded.last_evidence_digest,
                    updated_at = excluded.updated_at
                """,
                (
                    ticker,
                    horizon,
                    LABEL_POLICY_VERSION,
                    published,
                    pending_label,
                    pending_count,
                    pending_date,
                    evidence_digest,
                    now,
                ),
            )
            connection.execute(
                """
                INSERT INTO label_observations(
                    ticker, horizon, policy_version, observation_date,
                    evidence_digest, raw_score, raw_label, published_label,
                    component_hashes_json, contributions_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticker,
                    horizon,
                    LABEL_POLICY_VERSION,
                    observation_date,
                    evidence_digest,
                    raw_score,
                    raw_label,
                    published,
                    json.dumps(component_hashes, sort_keys=True),
                    json.dumps(contribution_rows, sort_keys=True),
                    now,
                ),
            )
            diff = self._build_diff(
                previous_observation,
                evidence_digest=evidence_digest,
                raw_score=raw_score,
                raw_label=raw_label,
                published_label=published,
                component_hashes=component_hashes,
                contributions=contribution_rows,
            )
            return LabelPolicyResult(
                published_label=published,
                reason=f"{reason} Calibration: {CALIBRATION_BASIS}.",
                run_diff=diff,
            )
