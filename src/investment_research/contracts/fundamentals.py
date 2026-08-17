"""Schemas for data ingestion and agent outputs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple


# --- Snapshot adequacy -------------------------------------------------------
#
# When a `FundamentalSnapshot` is complete enough to be scored at all. This is
# part of the snapshot contract rather than scoring policy: the three callers
# are all snapshot *producers* — the FMP provider, the ingestion service, and
# the operator-import store — and none of them scores anything. They previously
# reached into `scoring/dimensions.py` for these three names, which put a
# provider client on the scorer's import path for a completeness check.
#
# The values are frozen by `fundamental-rank-v3` in the same way the dimension
# weights are: relaxing one admits companies that are currently withheld, which
# is a fail-closed policy change and needs promotion evidence.

#: Statement fields that must be present for a snapshot to be scoreable.
CORE_FIELDS = [
    "latest_revenue",
    "latest_operating_income",
    "latest_net_income",
    "latest_free_cash_flow",
    "latest_operating_cash_flow",
    "latest_total_debt",
    "latest_cash",
    "latest_equity",
    "latest_current_assets",
    "latest_current_liabilities",
    "market_cap",
]

#: Minimum usable annual revenue observations before a snapshot is eligible.
MIN_ANNUAL_REVENUE_POINTS = 3

#: Fraction of `CORE_FIELDS` that may be missing before a snapshot is withheld.
MAX_CORE_MISSING_RATIO = 0.35


@dataclass
class FundamentalSnapshot:
    ticker: str
    market: str
    currency: str
    sector: str
    industry: str
    as_of_date: str
    fiscal_period_end: str
    raw_statements: Dict[str, Dict[str, Dict[str, Any]]]
    derived_metrics: Dict[str, Any]
    missing_fields: List[str]
    eligibility_status: str
    eligibility_reasons: List[str]
    source_freshness: Dict[str, Any]
    source_version: str = "yfinance"
    data_quality_score: float = 0.0
    # Basis of the scored point values: "audited_annual" or
    # "unaudited_interim_ttm" when a fresher quarterly overlay was applied.
    statement_basis: str = "audited_annual"
    # Age of the statement actually scored, which differs from
    # annual_statement_age_days whenever an interim overlay is in force.
    effective_statement_age_days: Optional[int] = None
    effective_period_end: str = ""
    # Per-field record of where each scored value came from, so a fallback is
    # never silent. Keyed by field name; values are FieldProvenance dicts.
    field_provenance: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.data_quality_score = _bounded_percent(
            self.data_quality_score,
            "data_quality_score",
        )
        if not self.effective_period_end:
            self.effective_period_end = self.fiscal_period_end

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "FundamentalSnapshot":
        return cls(**payload)


@dataclass
class EvidencePoint:
    metric: str
    value: float
    peer_median: float
    impact: str
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class FundamentalAgentOutput:
    ticker: str
    market: str
    currency: str
    as_of_date: str
    fiscal_period_end: str
    eligibility_status: str
    data_quality_score: float
    timestamp: str
    alpha_score: float
    raw_quality_score: float
    raw_growth_score: float
    raw_safety_score: float
    raw_valuation_score: float
    top_drivers: List[Tuple[str, float]]
    red_flags: List[str]
    key_metrics: Dict[str, Any]
    confidence: str
    peer_group_type: Optional[str] = None
    peer_group_label: Optional[str] = None
    peer_count: Optional[int] = None
    peer_quality: Optional[str] = None
    suppressed_dimensions: Dict[str, str] = field(default_factory=dict)
    suppressed_metrics: Dict[str, str] = field(default_factory=dict)
    dimension_weights: Dict[str, float] = field(default_factory=dict)
    annual_statement_age_days: Optional[int] = None
    # Age and basis of the statement actually scored. Confidence reads these in
    # preference to annual_statement_age_days so that a fresh interim view is
    # credited, and disclosed, rather than being penalised as a stale annual.
    effective_statement_age_days: Optional[int] = None
    statement_basis: str = "audited_annual"
    effective_period_end: Optional[str] = None
    model_score_12m: Optional[float] = None
    model_score_blend: Optional[float] = None
    model_rank_12m: Optional[float] = None
    model_rank_blend: Optional[float] = None
    model_ensemble_score: Optional[float] = None
    model_ensemble_rank: Optional[float] = None
    model_rank_gap: Optional[float] = None
    model_consensus_flag: Optional[bool] = None
    model_disagreement_flag: Optional[bool] = None
    model_confidence_bucket: Optional[str] = None
    model_ensemble_method: Optional[str] = None
    model_artifact_versions: Optional[Dict[str, Any]] = None
    model_regime_gate_pass: Optional[bool] = None
    llm_explanation: Optional[str] = None
    evidence: List[Dict[str, Any]] = field(default_factory=list)
    agent_version: str = "1.2.0"

    def __post_init__(self) -> None:
        self.data_quality_score = _bounded_percent(
            self.data_quality_score,
            "data_quality_score",
        )
        self.alpha_score = _bounded_percent(self.alpha_score, "alpha_score")

    def has_model_signal(self) -> bool:
        return self.model_ensemble_rank is not None

    @staticmethod
    def _optional_float(value: Any) -> Optional[float]:
        if value is None:
            return None
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            return None
        if parsed != parsed:
            return None
        return parsed

    @staticmethod
    def _optional_bool(value: Any) -> Optional[bool]:
        if value is None:
            return None
        try:
            return bool(value)
        except TypeError:
            return None

    def model_signal(self) -> Optional[Dict[str, Any]]:
        if not self.has_model_signal():
            return None

        return {
            "signal_type": "validated_ensemble_rank",
            "is_forecast": False,
            "score_12m": self._optional_float(self.model_score_12m),
            "score_blend": self._optional_float(self.model_score_blend),
            "rank_12m": self._optional_float(self.model_rank_12m),
            "rank_blend": self._optional_float(self.model_rank_blend),
            "ensemble_score": self._optional_float(self.model_ensemble_score),
            "ensemble_rank": self._optional_float(self.model_ensemble_rank),
            "rank_gap": self._optional_float(self.model_rank_gap),
            "consensus": self._optional_bool(self.model_consensus_flag),
            "disagreement": self._optional_bool(self.model_disagreement_flag),
            "confidence_bucket": self.model_confidence_bucket,
            "ensemble_method": self.model_ensemble_method,
            "artifact_versions": self.model_artifact_versions,
            "regime_gate_pass": self._optional_bool(self.model_regime_gate_pass),
        }

    def _model_signal_narrative(self) -> str:
        signal = self.model_signal()
        if signal is None:
            return ""

        method = signal["ensemble_method"] or "validated ensemble"
        confidence = signal["confidence_bucket"] or "unbucketed"
        ensemble_rank = signal["ensemble_rank"]
        rank_text = f"{ensemble_rank:.1%}" if ensemble_rank is not None else "unranked"
        disagreement = " Model disagreement is flagged." if signal["disagreement"] else ""
        regime_caution = (
            " Current regime gate is failing, so historical model calibration may be less reliable."
            if signal["regime_gate_pass"] is False
            else ""
        )
        return (
            f" Model signal: {method} ranks it at {rank_text} "
            f"with {confidence} model confidence.{disagreement} "
            "This is a learned ranking signal, not a factual forecast."
            f"{regime_caution}"
        )

    def to_narrative(self) -> str:
        drivers = ", ".join(f"{name} ({value:+.2f})" for name, value in self.top_drivers)
        red_flags = "; ".join(self.red_flags) if self.red_flags else "None identified"
        return (
            f"{self.ticker} scored {self.alpha_score:.1f}/100 on long-term fundamentals. "
            f"Top drivers: {drivers or 'insufficient evidence'}. "
            f"Risk flags: {red_flags}."
            + self._model_signal_narrative()
        )

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["model_signal"] = self.model_signal()
        return payload


def _bounded_percent(value: Any, field_name: str) -> float:
    """Validate the repository-wide 0-100 score contract."""

    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be numeric") from exc
    if parsed != parsed or not 0.0 <= parsed <= 100.0:
        raise ValueError(f"{field_name} must be between 0 and 100")
    return parsed
