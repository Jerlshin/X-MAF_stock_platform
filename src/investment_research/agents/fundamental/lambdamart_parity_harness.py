"""Parity harness for live-style LambdaMART feature generation."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import pandas as pd

from investment_research.platform.paths import US_DATASETS_ROOT

from investment_research.agents.fundamental.lambdamart_feature_contract import (
    LambdamartFeatureContract,
    load_default_lambdamart_feature_contract,
)
from investment_research.data.fundamental.datasetBuilder import (
    RAW_FACTOR_FEATURES,
    add_sector_relative_features,
    build_alpha_factors,
)
from investment_research.models.fundamental.train_lambdamart_walk_forward import _json_default


DEFAULT_RAW_PANEL_PATH = str(
    US_DATASETS_ROOT / "lambdamart" / "v2_sector_regime" / "lambdamart_raw_US.parquet"
)
DEFAULT_METADATA_COLUMNS = ("query_id", "ticker", "rebalance_date", "market", "sector", "query_id_mkt", "query_id_sector")


@dataclass(frozen=True)
class ParityReport:
    """Summary of generated live-style features compared with raw training rows."""

    as_of_date: str
    row_count: int
    feature_count: int
    compared_cells: int
    mismatch_count: int
    max_abs_diff: float
    max_rel_diff: float
    compared_tickers: tuple[str, ...]
    feature_diffs: pd.DataFrame

    @property
    def ok(self) -> bool:
        return self.mismatch_count == 0

    def to_dict(self, top_n: int = 15) -> dict[str, Any]:
        worst = self.feature_diffs.sort_values(
            ["mismatch_count", "max_abs_diff"],
            ascending=[False, False],
        ).head(top_n)
        return {
            "as_of_date": self.as_of_date,
            "row_count": self.row_count,
            "feature_count": self.feature_count,
            "compared_cells": self.compared_cells,
            "mismatch_count": self.mismatch_count,
            "max_abs_diff": self.max_abs_diff,
            "max_rel_diff": self.max_rel_diff,
            "compared_tickers": list(self.compared_tickers),
            "ok": self.ok,
            "worst_features": worst.to_dict(orient="records"),
        }

    def raise_for_mismatches(self) -> None:
        if not self.ok:
            raise AssertionError(
                f"LambdaMART feature parity failed with {self.mismatch_count} mismatched cells. "
                f"Max absolute diff={self.max_abs_diff:.6g}, max relative diff={self.max_rel_diff:.6g}."
            )


def load_lambdamart_raw_panel(path: str | Path = DEFAULT_RAW_PANEL_PATH) -> pd.DataFrame:
    """Load the historical raw LambdaMART panel used as the parity reference."""
    panel_path = Path(path)
    if not panel_path.exists():
        raise FileNotFoundError(f"Historical LambdaMART raw panel not found: {panel_path}")
    frame = pd.read_parquet(panel_path).copy()
    if "rebalance_date" in frame.columns:
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"]).dt.normalize()
    if "query_id" in frame.columns:
        frame["query_id"] = frame["query_id"].astype(str)
    return frame


def select_historical_query(
    raw_panel: pd.DataFrame,
    as_of_date: str | pd.Timestamp,
) -> pd.DataFrame:
    """Return every stock in the historical rebalance query for an as-of date."""
    if "rebalance_date" not in raw_panel.columns:
        raise ValueError("Raw panel is missing rebalance_date.")
    as_of = pd.Timestamp(as_of_date).normalize()
    query = raw_panel[pd.to_datetime(raw_panel["rebalance_date"]).dt.normalize().eq(as_of)].copy()
    if query.empty:
        available = sorted(pd.to_datetime(raw_panel["rebalance_date"]).dt.normalize().dropna().unique())
        sample = [pd.Timestamp(value).date().isoformat() for value in available[-5:]]
        raise ValueError(f"No rows found for as_of_date={as_of.date().isoformat()}. Recent available dates: {sample}")
    return query.sort_values(["query_id", "ticker"]).reset_index(drop=True)


def _as_float(value: Any) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return np.nan
    return parsed if pd.notna(parsed) else np.nan


def _historical_base_metrics(row: pd.Series) -> dict[str, Any]:
    metrics = {feature: _as_float(row.get(feature, np.nan)) for feature in RAW_FACTOR_FEATURES}
    if "revenue_accel" in metrics:
        metrics["revenue_acceleration"] = metrics["revenue_accel"]
    return metrics


def build_live_style_frame_from_historical_query(
    query_frame: pd.DataFrame,
    *,
    feature_contract: LambdamartFeatureContract | None = None,
) -> pd.DataFrame:
    """
    Replay historical raw factors through the live-style feature transformation.

    This intentionally starts from raw point-in-time factor values, recomputes
    composite alpha and sector-relative features, then copies the historical
    regime features for the same rebalance date.
    """
    if query_frame.empty:
        raise ValueError("query_frame must contain at least one historical row.")

    contract = feature_contract or load_default_lambdamart_feature_contract()
    rows: list[dict[str, Any]] = []
    for _, row in query_frame.iterrows():
        metadata = {column: row[column] for column in DEFAULT_METADATA_COLUMNS if column in query_frame.columns}
        base_metrics = _historical_base_metrics(row)
        factors = build_alpha_factors(base_metrics)
        rows.append({**metadata, "market_cap": base_metrics["market_cap"], **factors})

    generated = pd.DataFrame(rows)
    if "rebalance_date" in generated.columns:
        generated["rebalance_date"] = pd.to_datetime(generated["rebalance_date"]).dt.normalize()
    generated = add_sector_relative_features(generated)

    regime_cols = [feature for feature in contract.feature_columns if feature.startswith("regime_") and feature in query_frame.columns]
    if regime_cols:
        regime_source = query_frame[["query_id", "ticker", *regime_cols]].copy()
        regime_source["query_id"] = regime_source["query_id"].astype(str)
        generated["query_id"] = generated["query_id"].astype(str)
        generated = generated.merge(regime_source, on=["query_id", "ticker"], how="left", validate="one_to_one")

    return contract.align_frame(generated, fill_missing_features=True, include_extra_columns=False)


def _comparison_members(
    frame: pd.DataFrame,
    tickers: Iterable[str] | None,
) -> pd.DataFrame:
    if not tickers:
        return frame.copy()
    ticker_set = {ticker.strip().upper() for ticker in tickers if ticker.strip()}
    selected = frame[frame["ticker"].astype(str).str.upper().isin(ticker_set)].copy()
    if selected.empty:
        raise ValueError(f"No comparison rows found for requested tickers: {sorted(ticker_set)}")
    return selected


def compare_feature_frames(
    generated: pd.DataFrame,
    reference: pd.DataFrame,
    feature_columns: Sequence[str],
    *,
    as_of_date: str,
    tickers: Iterable[str] | None = None,
    atol: float = 1e-9,
    rtol: float = 1e-6,
) -> ParityReport:
    """Compare generated live-style features against reference raw-panel features."""
    generated_selected = _comparison_members(generated, tickers)
    reference_selected = _comparison_members(reference, tickers)
    merged = generated_selected[["query_id", "ticker", *feature_columns]].merge(
        reference_selected[["query_id", "ticker", *feature_columns]],
        on=["query_id", "ticker"],
        how="inner",
        suffixes=("_generated", "_reference"),
        validate="one_to_one",
    )
    if merged.empty:
        raise ValueError("No overlapping query_id/ticker rows to compare.")

    rows = []
    total_mismatches = 0
    max_abs = 0.0
    max_rel = 0.0
    compared_cells = int(len(merged) * len(feature_columns))
    for feature in feature_columns:
        generated_values = pd.to_numeric(merged[f"{feature}_generated"], errors="coerce")
        reference_values = pd.to_numeric(merged[f"{feature}_reference"], errors="coerce")
        both_missing = generated_values.isna() & reference_values.isna()
        abs_diff = (generated_values - reference_values).abs()
        denominator = pd.concat(
            [generated_values.abs(), reference_values.abs(), pd.Series(1.0, index=merged.index)],
            axis=1,
        ).max(axis=1)
        rel_diff = abs_diff / denominator
        close = np.isclose(
            generated_values.fillna(0.0).to_numpy(dtype=float),
            reference_values.fillna(0.0).to_numpy(dtype=float),
            atol=atol,
            rtol=rtol,
        )
        missing_mismatch = generated_values.isna() ^ reference_values.isna()
        mismatch = (~both_missing) & (~pd.Series(close, index=merged.index) | missing_mismatch)
        mismatch_count = int(mismatch.sum())
        total_mismatches += mismatch_count
        feature_max_abs = float(abs_diff.fillna(0.0).max()) if not abs_diff.empty else 0.0
        feature_max_rel = float(rel_diff.fillna(0.0).max()) if not rel_diff.empty else 0.0
        max_abs = max(max_abs, feature_max_abs)
        max_rel = max(max_rel, feature_max_rel)
        rows.append(
            {
                "feature": feature,
                "mismatch_count": mismatch_count,
                "missing_mismatch_count": int(missing_mismatch.sum()),
                "max_abs_diff": feature_max_abs,
                "max_rel_diff": feature_max_rel,
                "generated_missing_count": int(generated_values.isna().sum()),
                "reference_missing_count": int(reference_values.isna().sum()),
            }
        )

    return ParityReport(
        as_of_date=as_of_date,
        row_count=int(len(merged)),
        feature_count=int(len(feature_columns)),
        compared_cells=compared_cells,
        mismatch_count=int(total_mismatches),
        max_abs_diff=max_abs,
        max_rel_diff=max_rel,
        compared_tickers=tuple(merged["ticker"].astype(str).tolist()),
        feature_diffs=pd.DataFrame(rows),
    )


def run_historical_lambdamart_parity(
    *,
    as_of_date: str,
    raw_panel_path: str | Path = DEFAULT_RAW_PANEL_PATH,
    feature_contract: LambdamartFeatureContract | None = None,
    tickers: Iterable[str] | None = None,
    atol: float = 1e-9,
    rtol: float = 1e-6,
) -> ParityReport:
    """
    Generate live-style historical features and compare them to raw training rows.

    The full historical query is always replayed first so sector-relative
    percentiles and z-scores use the same peer universe as training. `tickers`
    only narrows the final comparison.
    """
    contract = feature_contract or load_default_lambdamart_feature_contract()
    raw_panel = load_lambdamart_raw_panel(raw_panel_path)
    reference_query = select_historical_query(raw_panel, as_of_date)
    generated = build_live_style_frame_from_historical_query(reference_query, feature_contract=contract)
    reference = contract.align_frame(reference_query, fill_missing_features=False, include_extra_columns=False)
    return compare_feature_frames(
        generated,
        reference,
        contract.feature_columns,
        as_of_date=pd.Timestamp(as_of_date).date().isoformat(),
        tickers=tickers,
        atol=atol,
        rtol=rtol,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Check live LambdaMART feature parity against a historical raw panel.")
    parser.add_argument("--as-of-date", required=True, help="Historical rebalance/as-of date, e.g. 2025-03-31.")
    parser.add_argument("--raw-panel", default=DEFAULT_RAW_PANEL_PATH, help="Path to lambdamart_raw_US.parquet.")
    parser.add_argument("--artifact-dir", default="", help="Artifact directory containing feature_columns.json.")
    parser.add_argument("--tickers", nargs="*", default=None, help="Optional tickers to compare after full-query replay.")
    parser.add_argument("--atol", type=float, default=1e-9, help="Absolute tolerance for numeric parity.")
    parser.add_argument("--rtol", type=float, default=1e-6, help="Relative tolerance for numeric parity.")
    parser.add_argument("--fail-on-mismatch", action="store_true", help="Exit non-zero if any feature mismatch is found.")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    contract = (
        LambdamartFeatureContract.from_artifact_dir(args.artifact_dir)
        if args.artifact_dir
        else load_default_lambdamart_feature_contract()
    )
    report = run_historical_lambdamart_parity(
        as_of_date=args.as_of_date,
        raw_panel_path=args.raw_panel,
        feature_contract=contract,
        tickers=args.tickers,
        atol=args.atol,
        rtol=args.rtol,
    )
    print(json.dumps(report.to_dict(), indent=2, default=_json_default))
    if args.fail_on_mismatch:
        report.raise_for_mismatches()


if __name__ == "__main__":
    main()
