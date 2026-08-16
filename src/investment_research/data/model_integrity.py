"""Point-in-time and freshness safeguards for model feature panels.

This module deliberately keeps model-data approval separate from feature
generation. A feature frame can satisfy the saved column contract and still be
unsafe because its source artifact is quarantined, its observations are stale,
or its values were not available at the decision timestamp.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from investment_research.platform.paths import CONFIG_ROOT


DEFAULT_MODEL_SAFETY_CONFIG = CONFIG_ROOT / "model_safety.json"
VALID_ARTIFACT_STATUSES = frozenset({"approved", "conditional", "quarantined"})
BLOCKING_SEVERITY = "blocking"
WARNING_SEVERITY = "warning"


@dataclass(frozen=True)
class ModelSafetyPolicy:
    """Approval and lineage requirements for one market's saved artifacts."""

    market: str
    artifact_status: str
    max_panel_age_days: int
    reason_codes: tuple[str, ...]
    required_runtime_lineage_columns: tuple[str, ...]
    required_training_lineage_columns: tuple[str, ...]

    @property
    def artifact_permitted(self) -> bool:
        return self.artifact_status in {"approved", "conditional"}


@dataclass(frozen=True)
class IntegrityFinding:
    """One actionable result from a model-data integrity audit."""

    code: str
    severity: str
    message: str
    details: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RuntimeModelSafety:
    """Safety decision attached to every live model-frame resolution."""

    market: str
    artifact_status: str
    decision_date: str
    latest_rebalance_date: str | None
    panel_age_days: int | None
    allowed: bool
    findings: tuple[IntegrityFinding, ...]
    # Row labels the caller must drop before scoring. A row listed here failed a
    # per-row requirement (currently: no point-in-time ownership evidence) that
    # disqualifies that row alone rather than the whole frame.
    unscorable_rows: tuple[Any, ...] = ()

    @property
    def finding_codes(self) -> tuple[str, ...]:
        return tuple(finding.code for finding in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "artifact_status": self.artifact_status,
            "decision_date": self.decision_date,
            "latest_rebalance_date": self.latest_rebalance_date,
            "panel_age_days": self.panel_age_days,
            "allowed": self.allowed,
            "findings": [finding.to_dict() for finding in self.findings],
            "unscorable_rows": len(self.unscorable_rows),
        }


@dataclass(frozen=True)
class PanelIntegrityReport:
    """Full-history audit result for a training or prepared feature panel."""

    market: str
    panel_path: str
    row_count: int
    ticker_count: int
    earliest_rebalance_date: str | None
    latest_rebalance_date: str | None
    findings: tuple[IntegrityFinding, ...]

    @property
    def blocking(self) -> bool:
        return any(finding.severity == BLOCKING_SEVERITY for finding in self.findings)

    @property
    def warning_count(self) -> int:
        return sum(finding.severity == WARNING_SEVERITY for finding in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "panel_path": self.panel_path,
            "row_count": self.row_count,
            "ticker_count": self.ticker_count,
            "earliest_rebalance_date": self.earliest_rebalance_date,
            "latest_rebalance_date": self.latest_rebalance_date,
            "blocking": self.blocking,
            "warning_count": self.warning_count,
            "findings": [finding.to_dict() for finding in self.findings],
        }


def _normalized_market(value: str) -> str:
    market = str(value or "").strip().upper()
    aliases = {"IN": "INDIA", "NSE": "INDIA", "USA": "US", "UNITED_STATES": "US"}
    return aliases.get(market, market)


def load_model_safety_policy(
    market: str,
    config_path: str | Path = DEFAULT_MODEL_SAFETY_CONFIG,
) -> ModelSafetyPolicy:
    """Load one market policy; missing or malformed approval fails closed."""

    normalized = _normalized_market(market)
    path = Path(config_path)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        raw = payload["markets"][normalized]
        status = str(raw["artifact_status"]).strip().lower()
        if status not in VALID_ARTIFACT_STATUSES:
            raise ValueError(f"invalid artifact_status={status!r}")
        max_age = int(raw["max_panel_age_days"])
        if max_age < 0:
            raise ValueError("max_panel_age_days must be non-negative")
        return ModelSafetyPolicy(
            market=normalized,
            artifact_status=status,
            max_panel_age_days=max_age,
            reason_codes=tuple(str(item) for item in raw.get("reason_codes", [])),
            required_runtime_lineage_columns=tuple(
                str(item) for item in raw.get("required_runtime_lineage_columns", [])
            ),
            required_training_lineage_columns=tuple(
                str(item) for item in raw.get("required_training_lineage_columns", [])
            ),
        )
    except Exception as exc:
        return ModelSafetyPolicy(
            market=normalized,
            artifact_status="quarantined",
            max_panel_age_days=0,
            reason_codes=(f"model_safety_config_error:{type(exc).__name__}",),
            required_runtime_lineage_columns=(),
            required_training_lineage_columns=(),
        )


def _finding(code: str, severity: str, message: str, **details: Any) -> IntegrityFinding:
    return IntegrityFinding(code=code, severity=severity, message=message, details=details)


def _date_series(frame: pd.DataFrame, column: str) -> pd.Series:
    return pd.to_datetime(frame[column], errors="coerce").dt.normalize()


def _is_information_availability_column(column: str) -> bool:
    """Return whether a lineage date must be known by the rebalance date.

    Validity-window end dates describe how long membership remains effective;
    they are not publication timestamps and may legitimately be in the future.
    """

    return not column.endswith("_effective_to")


def _iso_timestamp(value: pd.Timestamp | None) -> str | None:
    if value is None or pd.isna(value):
        return None
    return pd.Timestamp(value).date().isoformat()


def assess_runtime_model_frame(
    frame: pd.DataFrame | None,
    *,
    market: str,
    decision_date: str | date | pd.Timestamp,
    policy: ModelSafetyPolicy | None = None,
) -> RuntimeModelSafety:
    """Return a fail-closed decision for a frame entering live model scoring."""

    active_policy = policy or load_model_safety_policy(market)
    decision = pd.Timestamp(decision_date).normalize()
    findings: list[IntegrityFinding] = []
    # Row labels the caller must drop before scoring. Populated when a row fails
    # a per-row requirement that does not justify rejecting the whole frame.
    unscorable_rows: list[Any] = []

    if not active_policy.artifact_permitted:
        findings.append(
            _finding(
                "artifact_quarantined",
                BLOCKING_SEVERITY,
                "The saved model artifact is not approved for live scoring.",
                reason_codes=list(active_policy.reason_codes),
            )
        )

    latest: pd.Timestamp | None = None
    age_days: int | None = None
    if frame is None or frame.empty:
        if active_policy.artifact_permitted:
            findings.append(
                _finding(
                    "empty_model_frame",
                    BLOCKING_SEVERITY,
                    "No model feature rows were available for the requested universe.",
                )
            )
    elif "rebalance_date" not in frame.columns:
        findings.append(
            _finding(
                "missing_rebalance_date",
                BLOCKING_SEVERITY,
                "Model feature rows do not identify their rebalance date.",
            )
        )
    else:
        rebalance = _date_series(frame, "rebalance_date")
        if rebalance.notna().sum() != len(frame):
            findings.append(
                _finding(
                    "invalid_rebalance_date",
                    BLOCKING_SEVERITY,
                    "Some model feature rows have missing or invalid rebalance dates.",
                    invalid_rows=int(rebalance.isna().sum()),
                )
            )
        if rebalance.notna().any():
            latest = pd.Timestamp(rebalance.max()).normalize()
            age_days = int((decision - latest).days)
            future_rows = int((rebalance > decision).sum())
            if future_rows:
                findings.append(
                    _finding(
                        "future_rebalance_rows",
                        BLOCKING_SEVERITY,
                        "Model features include rows after the decision date.",
                        future_rows=future_rows,
                    )
                )
            if age_days > active_policy.max_panel_age_days:
                findings.append(
                    _finding(
                        "stale_model_panel",
                        BLOCKING_SEVERITY,
                        "The newest model feature row is older than the configured live limit.",
                        age_days=age_days,
                        max_age_days=active_policy.max_panel_age_days,
                    )
                )

            for column in active_policy.required_runtime_lineage_columns:
                if column not in frame.columns:
                    findings.append(
                        _finding(
                            "missing_runtime_lineage",
                            BLOCKING_SEVERITY,
                            f"Required runtime lineage column {column!r} is missing.",
                            column=column,
                        )
                    )
                    continue
                available = _date_series(frame, column)
                if available.notna().sum() == 0:
                    findings.append(
                        _finding(
                            "empty_runtime_lineage",
                            BLOCKING_SEVERITY,
                            f"Required runtime lineage column {column!r} has no usable dates.",
                            column=column,
                        )
                    )
                    continue
                after_rebalance = int((available > rebalance).fillna(False).sum())
                after_decision = int((available > decision).fillna(False).sum())
                if after_rebalance or after_decision:
                    findings.append(
                        _finding(
                            "future_runtime_lineage",
                            BLOCKING_SEVERITY,
                            f"{column!r} contains values unavailable at the feature decision time.",
                            column=column,
                            after_rebalance_rows=after_rebalance,
                            after_decision_rows=after_decision,
                        )
                    )

            # Phase 5 carries an explicit availability indicator. The safety
            # requirement is that an ownership-empty row must not be scorable --
            # that is a property of the row, not of the batch. Blocking the whole
            # frame let a single ticker with no filed ownership evidence disable
            # the model for every other ticker in the run, which is stricter than
            # the rule needs to be and produced no safety benefit. Unqualified
            # rows are reported for removal instead, and the frame is only
            # blocked when nothing scorable is left.
            if "ownership_evidence_available" in frame.columns:
                evidence = pd.to_numeric(
                    frame["ownership_evidence_available"], errors="coerce"
                ).fillna(0.0)
                missing_evidence = int(evidence.le(0.0).sum())
                if missing_evidence:
                    if missing_evidence == len(frame):
                        findings.append(
                            _finding(
                                "missing_runtime_ownership_evidence",
                                BLOCKING_SEVERITY,
                                "No model row has the point-in-time ownership evidence Phase 5 requires.",
                                affected_rows=missing_evidence,
                                total_rows=int(len(frame)),
                            )
                        )
                    else:
                        findings.append(
                            _finding(
                                "dropped_rows_missing_ownership_evidence",
                                WARNING_SEVERITY,
                                "Rows without point-in-time ownership evidence are excluded from scoring.",
                                affected_rows=missing_evidence,
                                total_rows=int(len(frame)),
                            )
                        )
                        unscorable_rows.extend(frame.index[evidence.le(0.0)].tolist())
                if "ownership_available_at" not in frame.columns:
                    findings.append(
                        _finding(
                            "missing_runtime_ownership_lineage",
                            BLOCKING_SEVERITY,
                            "Phase-5 ownership features have no availability lineage.",
                        )
                    )
                else:
                    ownership_available = _date_series(frame, "ownership_available_at")
                    evidence_rows = evidence.gt(0.0)
                    missing_lineage = int((evidence_rows & ownership_available.isna()).sum())
                    future_lineage = int(
                        (
                            evidence_rows
                            & ownership_available.notna()
                            & ((ownership_available > rebalance) | (ownership_available > decision))
                        ).sum()
                    )
                    if missing_lineage:
                        findings.append(
                            _finding(
                                "empty_runtime_ownership_lineage",
                                BLOCKING_SEVERITY,
                                "Ownership evidence is present without an availability date.",
                                affected_rows=missing_lineage,
                            )
                        )
                    if future_lineage:
                        findings.append(
                            _finding(
                                "future_runtime_ownership_lineage",
                                BLOCKING_SEVERITY,
                                "Ownership evidence was not public at the feature decision time.",
                                affected_rows=future_lineage,
                            )
                        )

    return RuntimeModelSafety(
        market=active_policy.market,
        artifact_status=active_policy.artifact_status,
        decision_date=decision.date().isoformat(),
        latest_rebalance_date=_iso_timestamp(latest),
        panel_age_days=age_days,
        allowed=not any(finding.severity == BLOCKING_SEVERITY for finding in findings),
        findings=tuple(findings),
        unscorable_rows=tuple(unscorable_rows),
    )


def _unknown_sector_mask(values: pd.Series) -> pd.Series:
    normalized = values.fillna("").astype(str).str.strip().str.lower()
    return normalized.isin({"", "unknown", "unknown sector", "none", "nan"})


def _invariant_feature_finding(frame: pd.DataFrame, column: str) -> IntegrityFinding | None:
    if column not in frame.columns or "ticker" not in frame.columns:
        return None
    usable = frame[["ticker", column]].dropna(subset=[column])
    if usable.empty:
        return None
    observations = usable.groupby("ticker")[column].size()
    eligible_tickers = observations[observations >= 4].index
    if len(eligible_tickers) < 20:
        return None
    distinct = usable[usable["ticker"].isin(eligible_tickers)].groupby("ticker")[column].nunique()
    invariant_count = int(distinct.eq(1).sum())
    invariant_ratio = invariant_count / len(eligible_tickers)
    if invariant_ratio < 0.95:
        return None
    return _finding(
        "suspicious_historical_invariance",
        BLOCKING_SEVERITY,
        f"{column!r} is constant through history for nearly every sufficiently observed ticker.",
        column=column,
        invariant_tickers=invariant_count,
        eligible_tickers=int(len(eligible_tickers)),
        invariant_ratio=round(invariant_ratio, 6),
    )


def audit_model_panel(
    frame: pd.DataFrame,
    *,
    market: str,
    panel_path: str | Path = "<in-memory>",
    decision_date: str | date | pd.Timestamp | None = None,
    policy: ModelSafetyPolicy | None = None,
) -> PanelIntegrityReport:
    """Audit a full historical panel for PIT lineage and leakage signatures."""

    active_policy = policy or load_model_safety_policy(market)
    findings: list[IntegrityFinding] = []
    normalized_market = active_policy.market

    if not active_policy.artifact_permitted:
        findings.append(
            _finding(
                "artifact_quarantined",
                BLOCKING_SEVERITY,
                "The model trained from this panel is currently quarantined.",
                reason_codes=list(active_policy.reason_codes),
            )
        )

    required = ("rebalance_date", "ticker")
    missing_required = [column for column in required if column not in frame.columns]
    if missing_required:
        findings.append(
            _finding(
                "missing_panel_keys",
                BLOCKING_SEVERITY,
                "The panel is missing required observation keys.",
                columns=missing_required,
            )
        )

    for column in active_policy.required_training_lineage_columns:
        if column not in frame.columns:
            findings.append(
                _finding(
                    "missing_training_lineage",
                    BLOCKING_SEVERITY,
                    f"Required training lineage column {column!r} is missing.",
                    column=column,
                )
            )

    earliest: pd.Timestamp | None = None
    latest: pd.Timestamp | None = None
    rebalance = pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns]")
    if "rebalance_date" in frame.columns:
        rebalance = _date_series(frame, "rebalance_date")
        if rebalance.notna().any():
            earliest = pd.Timestamp(rebalance.min()).normalize()
            latest = pd.Timestamp(rebalance.max()).normalize()

        for column in set(active_policy.required_training_lineage_columns) & set(frame.columns):
            if not _is_information_availability_column(column):
                continue
            available = _date_series(frame, column)
            after_rebalance = int((available > rebalance).fillna(False).sum())
            if after_rebalance:
                findings.append(
                    _finding(
                        "future_training_lineage",
                        BLOCKING_SEVERITY,
                        f"{column!r} contains dates after the corresponding rebalance date.",
                        column=column,
                        affected_rows=after_rebalance,
                    )
                )

    if decision_date is not None:
        runtime = assess_runtime_model_frame(
            frame,
            market=normalized_market,
            decision_date=decision_date,
            policy=active_policy,
        )
        existing_codes = {finding.code for finding in findings}
        findings.extend(finding for finding in runtime.findings if finding.code not in existing_codes)

    if "sector" in frame.columns and len(frame):
        unknown_count = int(_unknown_sector_mask(frame["sector"]).sum())
        unknown_ratio = unknown_count / len(frame)
        if unknown_ratio > 0.20:
            severity = BLOCKING_SEVERITY if unknown_ratio > 0.50 else WARNING_SEVERITY
            findings.append(
                _finding(
                    "low_sector_coverage",
                    severity,
                    "Sector metadata coverage is too low for dependable peer-relative features.",
                    unknown_rows=unknown_count,
                    total_rows=int(len(frame)),
                    unknown_ratio=round(unknown_ratio, 6),
                )
            )

    for column in ("market_cap", "pe_ratio", "pb_ratio", "ps_ratio"):
        finding = _invariant_feature_finding(frame, column)
        if finding is not None:
            findings.append(finding)

    if not findings:
        findings.append(
            _finding(
                "panel_integrity_passed",
                "info",
                "No blocking or warning findings were detected by the configured checks.",
            )
        )

    ticker_count = int(frame["ticker"].nunique()) if "ticker" in frame.columns else 0
    return PanelIntegrityReport(
        market=normalized_market,
        panel_path=str(panel_path),
        row_count=int(len(frame)),
        ticker_count=ticker_count,
        earliest_rebalance_date=_iso_timestamp(earliest),
        latest_rebalance_date=_iso_timestamp(latest),
        findings=tuple(findings),
    )


def audit_model_panel_path(
    panel_path: str | Path,
    *,
    market: str,
    decision_date: str | date | pd.Timestamp | None = None,
) -> PanelIntegrityReport:
    path = Path(panel_path)
    if not path.exists():
        raise FileNotFoundError(f"Model feature panel not found: {path}")
    return audit_model_panel(
        pd.read_parquet(path),
        market=market,
        panel_path=path,
        decision_date=decision_date,
    )


def _format_findings(findings: Iterable[IntegrityFinding]) -> list[str]:
    return [f"[{finding.severity.upper()}] {finding.code}: {finding.message}" for finding in findings]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit a LambdaMART feature panel for PIT and freshness safety.")
    parser.add_argument("--market", required=True, choices=("US", "INDIA"))
    parser.add_argument("--panel", required=True)
    parser.add_argument("--decision-date", default=None, help="Optional live decision date for freshness checks.")
    parser.add_argument("--json", action="store_true", help="Print the structured report as JSON.")
    args = parser.parse_args(argv)

    report = audit_model_panel_path(
        args.panel,
        market=args.market,
        decision_date=args.decision_date,
    )
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(
            f"market={report.market} rows={report.row_count} tickers={report.ticker_count} "
            f"dates={report.earliest_rebalance_date}..{report.latest_rebalance_date}"
        )
        for line in _format_findings(report.findings):
            print(line)
    return 1 if report.blocking else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
