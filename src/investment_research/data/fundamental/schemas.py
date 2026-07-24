"""Schemas for data ingestion and agent outputs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple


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
    annual_statement_age_days: Optional[int] = None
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
    agent_version: str = "1.0.0"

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
