"""Prepare explicit Phase-4/5/6 LambdaMART panels without promoting artifacts.

The existing trainers infer every numeric column as a feature. This command
therefore writes a narrow panel containing only the versioned phase whitelist,
labels, identity fields, and point-in-time lineage. Production artifact folders
are deliberately outside this workflow; promotion follows walk-forward results.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pandas as pd

from investment_research.analysis.ownership.model_features import enrich_panel_with_ownership
from investment_research.data.ownership.store import OwnershipStore
from investment_research.models.fundamental.phase_feature_contracts import (
    phase_feature_columns,
    phase6_market_contract,
    validate_phase_panel,
)
from investment_research.models.fundamental.ownership_promotion import (
    OwnershipPromotionError,
    load_ownership_promotion_evidence,
)


PHASE_PANEL_METADATA = (
    "rebalance_date",
    "ticker",
    "market",
    "sector",
    "benchmark_etf",
    "benchmark_name",
    "query_id",
    "query_id_mkt",
    "query_id_sector",
    "price_as_of_date",
    "price_feature_as_of_date",
    "fundamental_period_end",
    "fundamental_available_at",
    "membership_effective_from",
    "membership_effective_to",
    "membership_available_at",
    "sector_as_of_date",
    "sector_available_at",
    "ownership_available_at",
    "ownership_snapshot_as_of_date",
    "stock_label_6m_start_date",
    "stock_label_6m_end_date",
    "stock_label_12m_start_date",
    "stock_label_12m_end_date",
    "benchmark_label_6m_start_date",
    "benchmark_label_6m_end_date",
    "benchmark_label_12m_start_date",
    "benchmark_label_12m_end_date",
)


class PhasePanelError(ValueError):
    """Raised when a candidate panel is not safe to enter retraining."""


def _read_frame(path: str | Path) -> pd.DataFrame:
    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"Phase panel not found: {resolved}")
    if resolved.suffix.lower() == ".parquet":
        return pd.read_parquet(resolved)
    if resolved.suffix.lower() in {".csv", ".txt"}:
        return pd.read_csv(resolved)
    raise ValueError("Phase panel must be parquet or CSV")


def _write_frame(frame: pd.DataFrame, path: str | Path) -> Path:
    resolved = Path(path).expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    if resolved.suffix.lower() == ".parquet":
        frame.to_parquet(resolved, index=False)
    elif resolved.suffix.lower() in {".csv", ".txt"}:
        frame.to_csv(resolved, index=False)
    else:
        raise ValueError("Phase panel output must be parquet or CSV")
    return resolved


def prepare_phase_training_panel(
    frame: pd.DataFrame,
    *,
    phase: int,
    market: str,
    ownership_store: OwnershipStore | None = None,
    ownership_mode: str | None = None,
    ownership_promotion_evidence: str | Path | None = None,
    minimum_mean_feature_coverage: float = 0.0,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Attach optional PIT ownership, validate lineage, and narrow features."""

    if not 0.0 <= minimum_mean_feature_coverage <= 1.0:
        raise ValueError("minimum_mean_feature_coverage must be between 0 and 1")
    if ownership_mode is None:
        ownership_mode = "candidate" if phase == 5 else "exclude"
    ownership_mode = str(ownership_mode).strip().lower()
    if ownership_mode not in {"exclude", "candidate", "promoted"}:
        raise ValueError("ownership_mode must be exclude, candidate, or promoted")
    if phase == 4 and ownership_mode != "exclude":
        raise ValueError("Phase 4 does not support ownership model features")
    if phase == 5 and ownership_mode != "candidate":
        raise ValueError("Phase 5 ownership is an experimental candidate, not promoted")
    if phase != 6 and ownership_promotion_evidence is not None:
        raise ValueError("Ownership promotion evidence applies only to Phase 6")

    include_ownership = phase == 5 or (
        phase == 6 and ownership_mode in {"candidate", "promoted"}
    )
    promotion_evidence = None
    if phase == 6 and ownership_mode == "promoted":
        if ownership_promotion_evidence is None:
            raise PhasePanelError(
                "Phase 6 promoted ownership requires passed promotion evidence"
            )
        try:
            promotion_evidence = load_ownership_promotion_evidence(
                ownership_promotion_evidence,
                expected_market=market,
                require_passed=True,
            )
        except (FileNotFoundError, OwnershipPromotionError) as exc:
            raise PhasePanelError(str(exc)) from exc

    candidate = frame.copy()
    if include_ownership and ownership_store is not None:
        candidate = enrich_panel_with_ownership(candidate, ownership_store)

    validation = validate_phase_panel(
        candidate,
        phase=phase,
        market=market,
        include_ownership=include_ownership if phase == 6 else None,
    )
    errors = list(validation.errors)
    if validation.mean_feature_coverage < minimum_mean_feature_coverage:
        errors.append(
            "mean feature coverage "
            f"{validation.mean_feature_coverage:.4f} is below "
            f"{minimum_mean_feature_coverage:.4f}"
        )
    if errors:
        raise PhasePanelError("; ".join(errors))

    features = phase_feature_columns(
        phase,
        market,
        include_ownership=include_ownership if phase == 6 else None,
    )
    if promotion_evidence is not None:
        selected_ownership = {
            feature for feature in features if feature.startswith("ownership_")
        }
        approved_ownership = set(
            promotion_evidence.get("ownership_feature_columns") or ()
        )
        unapproved = sorted(selected_ownership - approved_ownership)
        if unapproved:
            raise PhasePanelError(
                "Phase 6 contract contains ownership features not covered by "
                f"promotion evidence: {unapproved}"
            )
    label_columns = [column for column in candidate.columns if column.startswith("label_")]
    ordered = list(
        dict.fromkeys(
            [
                *(column for column in PHASE_PANEL_METADATA if column in candidate.columns),
                *features,
                *label_columns,
            ]
        )
    )
    prepared = candidate.loc[:, ordered].copy()
    report = {
        "validation": asdict(validation),
        "selected_feature_columns": list(features),
        "selected_feature_count": len(features),
        "label_columns": label_columns,
        "ownership_mode": ownership_mode,
        "promotion": {
            "production_artifacts_modified": False,
            "walk_forward_ic_ndcg_comparison_required": True,
            "historical_live_parity_required": True,
            "phase_3_signal_validation_required": phase == 5,
            "ownership_promotion_gate_passed": promotion_evidence is not None,
            "ready_for_automatic_promotion": False,
        },
    }
    if phase == 6:
        phase6_contract = phase6_market_contract(
            market,
            include_ownership=include_ownership,
        )
        report["phase6_factor_contract"] = {
            "common_factor_families": {
                name: list(columns)
                for name, columns in phase6_contract.common_factor_families.items()
            },
            "market_extension_families": {
                name: list(columns)
                for name, columns in phase6_contract.market_extension_families.items()
            },
            "ownership_included": phase6_contract.ownership_included,
        }
    return prepared, report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Prepare an explicit, PIT-validated Phase-4, Phase-5, or Phase-6 training panel."
    )
    parser.add_argument("--input-panel", required=True)
    parser.add_argument("--output-panel", required=True)
    parser.add_argument("--phase", required=True, type=int, choices=(4, 5, 6))
    parser.add_argument("--market", required=True, choices=("US", "IN", "INDIA"))
    parser.add_argument(
        "--ownership-store",
        help="Required to rebuild Phase-5 ownership features from filing-dated history",
    )
    parser.add_argument(
        "--ownership-mode",
        choices=("exclude", "candidate", "promoted"),
        default="exclude",
        help=(
            "Phase 6 ownership state: exclude by default, candidate for walk-forward "
            "experiments, or promoted with passed evidence"
        ),
    )
    parser.add_argument(
        "--ownership-promotion-evidence",
        help="Passed ownership_promotion_evidence.json required for Phase 6 promoted mode",
    )
    parser.add_argument(
        "--minimum-mean-feature-coverage",
        type=float,
        default=0.0,
        help="Optional candidate-panel coverage gate in [0,1]",
    )
    parser.add_argument("--report-output")
    parser.add_argument("--contract-output")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.phase == 5 and args.ownership_mode == "exclude":
        # Preserve Phase 5's established semantics while keeping Phase 6 safe
        # by default.
        args.ownership_mode = "candidate"
    if args.phase == 5 and not args.ownership_store:
        raise SystemExit("Phase 5 requires --ownership-store so features are rebuilt from PIT evidence")
    if (
        args.phase == 6
        and args.ownership_mode in {"candidate", "promoted"}
        and not args.ownership_store
    ):
        raise SystemExit(
            "Phase 6 candidate/promoted ownership requires --ownership-store so "
            "features are rebuilt from PIT evidence"
        )
    if args.phase == 6 and args.ownership_mode == "promoted" and not args.ownership_promotion_evidence:
        raise SystemExit(
            "Phase 6 promoted ownership requires --ownership-promotion-evidence"
        )
    store = None
    if args.ownership_store:
        ownership_path = Path(args.ownership_store).expanduser().resolve()
        if not ownership_path.exists():
            raise SystemExit(f"Ownership store not found: {ownership_path}")
        store = OwnershipStore(ownership_path)

    frame = _read_frame(args.input_panel)
    prepared, report = prepare_phase_training_panel(
        frame,
        phase=args.phase,
        market=args.market,
        ownership_store=store,
        ownership_mode=args.ownership_mode,
        ownership_promotion_evidence=args.ownership_promotion_evidence,
        minimum_mean_feature_coverage=args.minimum_mean_feature_coverage,
    )
    output = _write_frame(prepared, args.output_panel)
    report_path = (
        Path(args.report_output).expanduser().resolve()
        if args.report_output
        else output.with_suffix(".phase_validation.json")
    )
    contract_path = (
        Path(args.contract_output).expanduser().resolve()
        if args.contract_output
        else output.with_suffix(".feature_columns.json")
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    contract_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    contract_path.write_text(
        json.dumps(report["selected_feature_columns"], indent=2),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "output_panel": str(output),
                "report": str(report_path),
                "feature_contract": str(contract_path),
                "rows": int(len(prepared)),
                "features": int(report["selected_feature_count"]),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
