"""Go/no-go quality gate for the India LambdaMART panel.

This evaluator is intentionally broader than the generic LambdaMART validator:
it checks India panel structure, label quality, leakage canaries, feature
coverage, sector metadata, and optional store-backed price/benchmark checks.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from investment_research.platform.paths import INDIA_DATASETS_ROOT, REPORT_ARTIFACTS_ROOT

try:
    from investment_research.research.datasets.india_bhavcopy_stores import (
        BenchmarkStore,
        BhavcopyPriceStore,
        PITMembershipStore,
    )
    from investment_research.research.models.lambdamart_common import (  # noqa: F401
        infer_feature_columns,
        # Imported to fail the availability probe below if it is missing, not to
        # be called here.
        validate_query_integrity,
    )
    from investment_research.research.models.train_lambdamart_walk_forward import (
        build_walk_forward_folds,
        unique_query_periods,
    )
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.research.datasets.india_bhavcopy_stores import (
        BenchmarkStore,
        BhavcopyPriceStore,
        PITMembershipStore,
    )
    from investment_research.research.models.lambdamart_common import (
        infer_feature_columns,
    )
    from investment_research.research.models.train_lambdamart_walk_forward import (
        build_walk_forward_folds,
        unique_query_periods,
    )


REQUIRED_COLUMNS = (
    "rebalance_date",
    "ticker",
    "market",
    "sector",
    "query_id",
    "label_12m_excess",
    "label_6m_excess",
)
LABEL_COLUMNS = (
    "label_12m_excess",
    "label_6m_excess",
    "label_blended_6m12m_excess",
    "label_12m_excess_sector_demeaned",
    "label_blended_6m12m_excess_sector_demeaned",
)
FORWARD_NAME_MARKERS = ("future_", "fwd_", "next_")
DELIVERY_FEATURES = ("avg_delivery_qty_3m", "avg_delivery_pct_3m")
_INDIA_LAMBDAMART_DATA = INDIA_DATASETS_ROOT / "lambdamart" / "v3_bhavcopy"
_INDIA_BHAVCOPY_DATA = INDIA_DATASETS_ROOT / "bhavcopy_stores"
DEFAULT_OUTPUT_DIR = str(REPORT_ARTIFACTS_ROOT / "india_dataset_eval")
DEFAULT_PANEL = str(_INDIA_LAMBDAMART_DATA / "lambdamart_raw_IN.parquet")
DEFAULT_PRICE_STORE = str(_INDIA_BHAVCOPY_DATA / "bhavcopy_prices.parquet")
DEFAULT_BENCHMARK_STORE = str(_INDIA_BHAVCOPY_DATA / "benchmark_levels.parquet")
DEFAULT_MEMBERSHIP_STORE = str(_INDIA_BHAVCOPY_DATA / "pit_membership.parquet")


@dataclass
class StoreBundle:
    price_store: BhavcopyPriceStore | None = None
    benchmark_store: BenchmarkStore | None = None
    membership_store: PITMembershipStore | None = None
    load_errors: dict[str, str] | None = None


def _json_default(value: Any) -> Any:
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return pd.Timestamp(value).isoformat()
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return _float_or_none(value)
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _float_or_none(value: Any) -> float | None:
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(numeric) or math.isinf(numeric):
        return None
    return numeric


def _result(
    name: str,
    severity: str,
    passed: bool,
    detail: str,
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "severity": severity,
        "passed": bool(passed),
        "detail": detail,
        "metrics": metrics or {},
    }


def _read_panel(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FileNotFoundError(f"Panel not found: {path}")
    if path.suffix.lower() == ".parquet":
        frame = pd.read_parquet(path)
    elif path.suffix.lower() in {".csv", ".txt"}:
        frame = pd.read_csv(path)
    else:
        raise ValueError(f"Unsupported panel format for {path}. Use parquet or csv.")
    frame = frame.copy()
    for column in frame.columns:
        if column.endswith("_date") or column in {
            "rebalance_date",
            "as_of_date",
            "price_as_of_date",
            "fundamental_as_of_date",
            "membership_effective_from",
            "membership_effective_to",
        }:
            frame[column] = pd.to_datetime(frame[column], errors="coerce")
    return frame


def _existing(columns: Iterable[str], df: pd.DataFrame) -> list[str]:
    return [column for column in columns if column in df.columns]


def _stats(series: pd.Series) -> dict[str, Any]:
    numeric = pd.to_numeric(series, errors="coerce")
    non_null = numeric.dropna()
    return {
        "rows": int(series.shape[0]),
        "non_null_rows": int(non_null.shape[0]),
        "null_pct": _float_or_none(numeric.isna().mean() * 100.0),
        "mean": _float_or_none(non_null.mean()),
        "median": _float_or_none(non_null.median()),
        "std": _float_or_none(non_null.std()),
        "skew": _float_or_none(non_null.skew()),
        "min": _float_or_none(non_null.min()),
        "max": _float_or_none(non_null.max()),
    }


def _records(frame: pd.DataFrame, limit: int | None = None) -> list[dict[str, Any]]:
    if limit is not None:
        frame = frame.head(limit)
    if frame.empty:
        return []
    text = frame.to_json(orient="records", date_format="iso")
    return json.loads(text)


def _output_dir(args: argparse.Namespace) -> Path:
    if args.output_json:
        return Path(args.output_json).parent
    return Path(args.output_dir)


def _write_support_csv(args: argparse.Namespace, frame: pd.DataFrame, filename: str) -> str:
    if args.no_supporting_outputs:
        return ""
    output_dir = _output_dir(args)
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / filename
    frame.to_csv(path, index=False)
    return str(path)


def winsorize_labels_by_query(
    df: pd.DataFrame,
    label_cols: Iterable[str],
    quantile: float,
    query_col: str = "query_id",
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Clip label columns by query-local quantile bounds and summarize changes."""
    label_cols = [column for column in label_cols if column in df.columns]
    clipped = df.copy()
    summary: dict[str, Any] = {
        "enabled": bool(quantile and quantile > 0),
        "quantile": float(quantile or 0.0),
        "query_col": query_col,
        "labels": {},
    }
    if not summary["enabled"] or not label_cols:
        return clipped, summary
    if query_col not in clipped.columns:
        raise ValueError(f"Cannot winsorize labels without query column: {query_col}")

    lower_q = float(quantile)
    upper_q = 1.0 - lower_q
    if lower_q <= 0 or lower_q >= 0.5:
        raise ValueError("winsorization quantile must be > 0 and < 0.5")

    for label_col in label_cols:
        values = pd.to_numeric(clipped[label_col], errors="coerce")
        grouped = values.groupby(clipped[query_col].astype(str), sort=False)
        lower = grouped.transform(lambda series: series.quantile(lower_q))
        upper = grouped.transform(lambda series: series.quantile(upper_q))
        clipped_values = values.clip(lower=lower, upper=upper)
        clipped[label_col] = clipped_values

        bounds = (
            pd.DataFrame(
                {
                    query_col: clipped[query_col].astype(str),
                    "lower": lower,
                    "upper": upper,
                }
            )
            .drop_duplicates(subset=[query_col])
            .sort_values(query_col)
        )
        summary["labels"][label_col] = {
            "before": _stats(values),
            "after": _stats(clipped_values),
            "rows_clipped_low": int((values < lower).sum()),
            "rows_clipped_high": int((values > upper).sum()),
            "bounds": _records(bounds),
        }
    return clipped, summary


def _required_columns_present(df: pd.DataFrame) -> dict[str, Any]:
    missing = sorted(set(REQUIRED_COLUMNS) - set(df.columns))
    return _result(
        "required_columns_present",
        "blocking",
        not missing,
        "all required columns are present" if not missing else f"missing required columns: {missing}",
        {"missing": missing, "required": list(REQUIRED_COLUMNS)},
    )


def _dtypes_valid(df: pd.DataFrame, feature_cols: list[str]) -> dict[str, Any]:
    failures: list[str] = []
    if "rebalance_date" in df.columns:
        parsed = pd.to_datetime(df["rebalance_date"], errors="coerce")
        if parsed.isna().any():
            failures.append("rebalance_date contains unparseable values")
    else:
        failures.append("rebalance_date is missing")

    label_failures = []
    for column in _existing(LABEL_COLUMNS, df):
        converted = pd.to_numeric(df[column], errors="coerce")
        bad_non_null = converted.isna() & df[column].notna()
        if bad_non_null.any():
            label_failures.append(column)
    if label_failures:
        failures.append(f"label columns are not fully numeric: {label_failures}")

    feature_failures = [
        column
        for column in feature_cols
        if not (
            pd.api.types.is_numeric_dtype(df[column])
            or pd.api.types.is_bool_dtype(df[column])
        )
    ]
    if feature_failures:
        failures.append(f"feature columns are not numeric/bool: {feature_failures[:20]}")

    if "query_id" in df.columns:
        if df["query_id"].isna().any():
            failures.append("query_id contains null values")
    else:
        failures.append("query_id is missing")

    return _result(
        "dtypes_valid",
        "blocking",
        not failures,
        "date, label, feature, and query dtypes are valid" if not failures else "; ".join(failures),
        {"feature_count_checked": len(feature_cols), "failures": failures},
    )


def _no_duplicate_query_ticker(df: pd.DataFrame) -> dict[str, Any]:
    if not {"query_id", "ticker"}.issubset(df.columns):
        return _result("no_duplicate_query_ticker", "blocking", False, "query_id or ticker is missing")
    duplicate_count = int(df.duplicated(subset=["query_id", "ticker"]).sum())
    return _result(
        "no_duplicate_query_ticker",
        "blocking",
        duplicate_count == 0,
        "no duplicate query/ticker rows" if duplicate_count == 0 else f"{duplicate_count} duplicate rows found",
        {"duplicate_rows": duplicate_count},
    )


def _query_id_consistency(df: pd.DataFrame) -> dict[str, Any]:
    if not {"query_id", "rebalance_date"}.issubset(df.columns):
        return _result("query_id_consistency", "blocking", False, "query_id or rebalance_date is missing")
    query_dates = df[["query_id", "rebalance_date"]].drop_duplicates().copy()
    query_dates["query_id"] = query_dates["query_id"].astype(str)
    query_dates["rebalance_date"] = pd.to_datetime(query_dates["rebalance_date"], errors="coerce")
    dates_per_query = query_dates.groupby("query_id")["rebalance_date"].nunique(dropna=False)
    queries_per_date = query_dates.groupby("rebalance_date")["query_id"].nunique(dropna=False)
    bad_queries = dates_per_query[dates_per_query != 1]
    bad_dates = queries_per_date[queries_per_date != 1]
    passed = bad_queries.empty and bad_dates.empty
    return _result(
        "query_id_consistency",
        "blocking",
        passed,
        "query_id and rebalance_date are one-to-one" if passed else "query/date mapping is not one-to-one",
        {
            "queries_with_multiple_dates": int(bad_queries.shape[0]),
            "dates_with_multiple_queries": int(bad_dates.shape[0]),
            "bad_queries": {str(k): int(v) for k, v in bad_queries.head(20).items()},
            "bad_dates": {str(k): int(v) for k, v in bad_dates.head(20).items()},
        },
    )


def _market_is_in(df: pd.DataFrame) -> dict[str, Any]:
    if "market" not in df.columns:
        return _result("market_is_IN", "warning", False, "market column is missing")
    counts = df["market"].fillna("<NA>").astype(str).value_counts().to_dict()
    passed = set(counts) == {"IN"}
    return _result(
        "market_is_IN",
        "warning",
        passed,
        "all rows are market IN" if passed else f"non-IN market values present: {counts}",
        {"market_counts": {str(k): int(v) for k, v in counts.items()}},
    )


def _query_structure(df: pd.DataFrame, args: argparse.Namespace) -> list[dict[str, Any]]:
    if "query_id" not in df.columns:
        failed = _result("query_structure", "blocking", False, "query_id is missing")
        return [failed]
    sizes = df.groupby("query_id", sort=False).size()
    query_count = int(sizes.shape[0])
    min_query = int(sizes.min()) if not sizes.empty else 0
    median = float(sizes.median()) if not sizes.empty else 0.0
    iqr = float(sizes.quantile(0.75) - sizes.quantile(0.25)) if not sizes.empty else 0.0
    low_cutoff = median * float(args.query_dropout_ratio)
    small = sizes[sizes < args.min_query_size]
    unstable = sizes[sizes < low_cutoff] if low_cutoff > 0 else pd.Series(dtype=int)

    results = [
        _result(
            "min_query_count",
            "blocking",
            query_count >= args.min_query_count,
            f"{query_count} query dates found",
            {"query_count": query_count, "threshold": args.min_query_count},
        ),
        _result(
            "no_singleton_queries",
            "blocking",
            small.empty,
            f"all query groups have at least {args.min_query_size} names"
            if small.empty
            else f"{small.shape[0]} query groups are below {args.min_query_size} names",
            {
                "min_query_size": min_query,
                "threshold": args.min_query_size,
                "smallest_queries": {str(k): int(v) for k, v in sizes.sort_values().head(10).items()},
            },
        ),
        _result(
            "query_size_stability",
            "warning",
            unstable.empty,
            "query sizes are stable versus median"
            if unstable.empty
            else f"{unstable.shape[0]} query dates are below {args.query_dropout_ratio:.0%} of median size",
            {
                "median_query_size": _float_or_none(median),
                "iqr_query_size": _float_or_none(iqr),
                "dropout_cutoff": _float_or_none(low_cutoff),
                "flagged_queries": {str(k): int(v) for k, v in unstable.sort_values().head(20).items()},
            },
        ),
    ]

    if "rebalance_date" in df.columns:
        by_year = (
            df.assign(_year=pd.to_datetime(df["rebalance_date"], errors="coerce").dt.year)
            .dropna(subset=["_year"])
            .groupby("_year")["ticker" if "ticker" in df.columns else "query_id"]
            .nunique()
            .sort_index()
        )
        median_names = float(by_year.median()) if not by_year.empty else 0.0
        sparse = by_year[by_year < median_names * args.year_sparse_ratio] if median_names > 0 else by_year
        results.append(
            _result(
                "universe_coverage_over_time",
                "warning",
                sparse.empty,
                "yearly universe coverage is stable"
                if sparse.empty
                else f"{sparse.shape[0]} years have sparse universe coverage",
                {
                    "names_per_year": {str(int(k)): int(v) for k, v in by_year.items()},
                    "sparse_years": {str(int(k)): int(v) for k, v in sparse.items()},
                    "sparse_ratio": args.year_sparse_ratio,
                },
            )
        )
    else:
        results.append(_result("universe_coverage_over_time", "warning", False, "rebalance_date is missing"))
    return results


def _label_checks(df: pd.DataFrame, args: argparse.Namespace) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    label_col = args.label_col
    if label_col not in df.columns:
        return [_result("label_null_rate", "blocking", False, f"{label_col} is missing")]

    label = pd.to_numeric(df[label_col], errors="coerce")
    null_pct = float(label.isna().mean() * 100.0)
    results.append(
        _result(
            "label_null_rate",
            "blocking",
            null_pct < args.max_label_null_pct,
            f"{label_col} null rate is {null_pct:.3f}%",
            {"label_col": label_col, "null_pct": null_pct, "threshold": args.max_label_null_pct},
        )
    )
    distributions = {column: _stats(df[column]) for column in _existing(LABEL_COLUMNS, df)}
    results.append(
        _result(
            "label_distribution",
            "warning",
            True,
            "label distribution statistics recorded",
            distributions,
        )
    )

    extreme = df.assign(_abs_label=label.abs()).sort_values("_abs_label", ascending=False)
    extreme_rows = extreme.loc[extreme["_abs_label"] > args.extreme_label_abs_threshold].copy()
    keep_cols = [
        column
        for column in [
            "rebalance_date",
            "ticker",
            "sector",
            label_col,
            "label_6m_excess",
            "label_blended_6m12m_excess",
            "_abs_label",
        ]
        if column in extreme_rows.columns
    ]
    extreme_path = _write_support_csv(args, extreme_rows[keep_cols].head(args.top_extreme_rows), "extreme_labels.csv")
    results.append(
        _result(
            "label_extreme_tail",
            "warning",
            extreme_rows.empty,
            f"{extreme_rows.shape[0]} rows have abs({label_col}) > {args.extreme_label_abs_threshold}",
            {
                "threshold": args.extreme_label_abs_threshold,
                "extreme_rows": int(extreme_rows.shape[0]),
                "extreme_pct": _float_or_none(extreme_rows.shape[0] * 100.0 / max(len(df), 1)),
                "top_rows": _records(extreme_rows[keep_cols], args.top_extreme_rows),
                "csv_path": extreme_path,
            },
        )
    )

    _, winsor_summary = winsorize_labels_by_query(
        df,
        _existing(LABEL_COLUMNS, df),
        quantile=args.winsorize_quantile,
        query_col=args.query_col,
    )
    results.append(
        _result(
            "label_winsorization_preview",
            "warning",
            True,
            f"previewed query-local {args.winsorize_quantile:.2%}/{1 - args.winsorize_quantile:.2%} clipping",
            winsor_summary,
        )
    )

    if "label_outperform" in df.columns:
        base_rate = float(pd.to_numeric(df["label_outperform"], errors="coerce").mean())
        passed = args.min_outperform_base_rate <= base_rate <= args.max_outperform_base_rate
        results.append(
            _result(
                "outperform_base_rate",
                "warning",
                passed,
                f"label_outperform base rate is {base_rate:.3f}",
                {
                    "base_rate": base_rate,
                    "min": args.min_outperform_base_rate,
                    "max": args.max_outperform_base_rate,
                },
            )
        )
    else:
        results.append(_result("outperform_base_rate", "warning", False, "label_outperform is missing"))
    return results


def _resolve_benchmark_name(df: pd.DataFrame, args: argparse.Namespace) -> str:
    if args.benchmark_name != "auto":
        return args.benchmark_name
    if "benchmark_name" in df.columns and df["benchmark_name"].notna().any():
        return str(df["benchmark_name"].dropna().astype(str).mode().iloc[0])
    return "nifty500"


def _load_stores(df: pd.DataFrame, args: argparse.Namespace) -> StoreBundle:
    if args.skip_store_checks:
        return StoreBundle(load_errors={})
    errors: dict[str, str] = {}
    price_store = None
    benchmark_store = None
    membership_store = None
    try:
        if args.price_store:
            price_store = BhavcopyPriceStore(args.price_store)
    except Exception as exc:
        errors["price_store"] = str(exc)
    try:
        if args.benchmark_store:
            benchmark_store = BenchmarkStore(args.benchmark_store, benchmark_name=_resolve_benchmark_name(df, args))
    except Exception as exc:
        errors["benchmark_store"] = str(exc)
    try:
        if args.membership_store:
            membership_store = PITMembershipStore(args.membership_store)
    except Exception as exc:
        errors["membership_store"] = str(exc)
    return StoreBundle(price_store=price_store, benchmark_store=benchmark_store, membership_store=membership_store, load_errors=errors)


def _label_monotonicity_vs_forward_return(
    df: pd.DataFrame,
    args: argparse.Namespace,
    stores: StoreBundle,
) -> dict[str, Any]:
    if args.skip_store_checks:
        return _result("label_monotonicity_vs_forward_return", "blocking", True, "skipped by --skip-store-checks")
    if stores.price_store is None or stores.benchmark_store is None:
        return _result(
            "label_monotonicity_vs_forward_return",
            "blocking",
            False,
            "price and benchmark stores are required",
            {"store_load_errors": stores.load_errors or {}},
        )
    if not {"ticker", "rebalance_date", args.label_col}.issubset(df.columns):
        return _result("label_monotonicity_vs_forward_return", "blocking", False, "required columns are missing")

    sample_frame = df.dropna(subset=["ticker", "rebalance_date", args.label_col])
    if args.label_recompute_sample_size > 0 and len(sample_frame) > args.label_recompute_sample_size:
        sample_frame = sample_frame.sample(args.label_recompute_sample_size, random_state=args.random_seed)
    rows = []
    for _, row in sample_frame.iterrows():
        ticker = str(row["ticker"])
        rebalance_date = pd.Timestamp(row["rebalance_date"])
        stock_ret, stock_start, stock_end = stores.price_store.forward_return(
            ticker,
            rebalance_date,
            args.label_12m_observations,
        )
        bench_ret, bench_start, bench_end = stores.benchmark_store.forward_return(
            rebalance_date,
            args.label_12m_observations,
        )
        if pd.isna(stock_ret) or pd.isna(bench_ret):
            rows.append(
                {
                    "ticker": ticker,
                    "rebalance_date": rebalance_date,
                    "checked": False,
                    "reason": "missing_stock_or_benchmark_return",
                }
            )
            continue
        expected = float(stock_ret - bench_ret)
        actual = float(row[args.label_col])
        rows.append(
            {
                "ticker": ticker,
                "rebalance_date": rebalance_date,
                "checked": True,
                "actual_label": actual,
                "expected_label": expected,
                "abs_diff": abs(expected - actual),
                "stock_start_date": stock_start,
                "stock_end_date": stock_end,
                "benchmark_start_date": bench_start,
                "benchmark_end_date": bench_end,
            }
        )
    result_frame = pd.DataFrame(rows)
    checked = result_frame[result_frame.get("checked", False).eq(True)] if not result_frame.empty else result_frame
    max_abs_diff = float(checked["abs_diff"].max()) if not checked.empty else math.inf
    failures = checked[checked["abs_diff"] > args.label_recompute_tolerance] if not checked.empty else checked
    path = _write_support_csv(args, result_frame, "label_recompute_sample.csv")
    passed = not checked.empty and failures.empty
    return _result(
        "label_monotonicity_vs_forward_return",
        "blocking",
        passed,
        f"recomputed {len(checked)} sampled labels; max abs diff {max_abs_diff:.8f}"
        if not checked.empty
        else "no sampled labels could be recomputed",
        {
            "sample_rows": int(len(sample_frame)),
            "checked_rows": int(len(checked)),
            "failed_rows": int(len(failures)) if failures is not None else 0,
            "max_abs_diff": _float_or_none(max_abs_diff),
            "tolerance": args.label_recompute_tolerance,
            "csv_path": path,
            "store_load_errors": stores.load_errors or {},
        },
    )


def _leakage_checks(df: pd.DataFrame, feature_cols: list[str], args: argparse.Namespace) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if args.label_col in df.columns and feature_cols:
        label = pd.to_numeric(df[args.label_col], errors="coerce")
        working = df[feature_cols].replace([np.inf, -np.inf], np.nan)
        corrs = working.corrwith(label).dropna().sort_values(key=lambda series: series.abs(), ascending=False)
        max_abs = float(corrs.abs().max()) if not corrs.empty else 0.0
        top = {str(k): _float_or_none(v) for k, v in corrs.head(20).items()}
        results.append(
            _result(
                "feature_label_correlation_bounds",
                "blocking",
                max_abs < args.max_abs_feature_label_corr,
                f"max abs feature/label correlation is {max_abs:.3f}",
                {
                    "max_abs_corr": max_abs,
                    "threshold": args.max_abs_feature_label_corr,
                    "top_abs_correlations": top,
                },
            )
        )
    else:
        results.append(_result("feature_label_correlation_bounds", "blocking", False, "label or features missing"))

    if {"price_as_of_date", "rebalance_date"}.issubset(df.columns):
        price_as_of = pd.to_datetime(df["price_as_of_date"], errors="coerce")
        rebalance = pd.to_datetime(df["rebalance_date"], errors="coerce")
        bad = df[price_as_of > rebalance]
        results.append(
            _result(
                "as_of_not_after_rebalance",
                "blocking",
                bad.empty,
                "all price_as_of_date values are <= rebalance_date"
                if bad.empty
                else f"{bad.shape[0]} rows have price_as_of_date after rebalance_date",
                {"bad_rows": int(bad.shape[0]), "sample": _records(bad[["ticker", "rebalance_date", "price_as_of_date"]], 20)},
            )
        )
    else:
        results.append(_result("as_of_not_after_rebalance", "blocking", False, "price_as_of_date or rebalance_date missing"))

    suspicious = [
        column
        for column in feature_cols
        if any(marker in column.lower() for marker in FORWARD_NAME_MARKERS)
    ]
    results.append(
        _result(
            "no_forward_named_columns",
            "blocking",
            not suspicious,
            "no inferred feature names imply forward information"
            if not suspicious
            else f"forward-looking feature names found: {suspicious}",
            {"suspicious_feature_columns": suspicious},
        )
    )
    return results


def _membership_point_in_time(df: pd.DataFrame, args: argparse.Namespace, stores: StoreBundle) -> dict[str, Any]:
    if args.skip_store_checks:
        return _result("membership_point_in_time", "warning", True, "skipped by --skip-store-checks")
    if stores.membership_store is None:
        return _result(
            "membership_point_in_time",
            "warning",
            False,
            "membership store is unavailable",
            {"store_load_errors": stores.load_errors or {}},
        )
    sample_frame = df.dropna(subset=["ticker", "rebalance_date"])
    if args.membership_sample_size > 0 and len(sample_frame) > args.membership_sample_size:
        sample_frame = sample_frame.sample(args.membership_sample_size, random_state=args.random_seed)
    misses = []
    for _, row in sample_frame.iterrows():
        metadata = stores.membership_store.metadata_for(str(row["ticker"]), pd.Timestamp(row["rebalance_date"]))
        if not metadata:
            misses.append({"ticker": str(row["ticker"]), "rebalance_date": row["rebalance_date"]})
    miss_rate = len(misses) / max(len(sample_frame), 1)
    passed = miss_rate <= args.max_membership_miss_rate
    return _result(
        "membership_point_in_time",
        "warning",
        passed,
        f"membership miss rate in sample is {miss_rate:.3%}",
        {
            "sample_rows": int(len(sample_frame)),
            "misses": int(len(misses)),
            "miss_rate": miss_rate,
            "max_miss_rate": args.max_membership_miss_rate,
            "sample_misses": _records(pd.DataFrame(misses), 20),
            "store_load_errors": stores.load_errors or {},
        },
    )


def _feature_checks(df: pd.DataFrame, feature_cols: list[str], args: argparse.Namespace) -> list[dict[str, Any]]:
    if not feature_cols:
        return [_result("feature_missingness", "warning", False, "no inferred feature columns")]

    missing = (df[feature_cols].isna().mean() * 100.0).sort_values(ascending=False)
    missing_frame = missing.rename("missing_pct").reset_index().rename(columns={"index": "feature"})
    path = _write_support_csv(args, missing_frame, "feature_missingness.csv")
    high_missing = missing[missing > args.max_feature_missing_pct]
    nunique = df[feature_cols].nunique(dropna=True)
    all_null = df[feature_cols].columns[df[feature_cols].isna().all()].tolist()
    constant = sorted(nunique[nunique <= 1].index.tolist())

    results = [
        _result(
            "feature_missingness",
            "warning",
            high_missing.empty,
            "no features exceed missingness guard"
            if high_missing.empty
            else f"{high_missing.shape[0]} features exceed {args.max_feature_missing_pct:.1f}% missingness",
            {
                "feature_count": len(feature_cols),
                "threshold": args.max_feature_missing_pct,
                "high_missing_features": {str(k): _float_or_none(v) for k, v in high_missing.items()},
                "csv_path": path,
            },
        ),
        _result(
            "no_all_null_or_constant_features",
            "blocking",
            not all_null and not constant,
            "no all-null or constant inferred features"
            if not all_null and not constant
            else "all-null or constant inferred features found",
            {"all_null_features": sorted(all_null), "constant_features": constant},
        ),
    ]

    if "rebalance_date" in df.columns:
        years = pd.to_datetime(df["rebalance_date"], errors="coerce").dt.year
        coverage_rows = []
        for feature in feature_cols:
            by_year = df.assign(_year=years).groupby("_year")[feature].apply(lambda s: float(s.isna().mean() * 100.0))
            for year, value in by_year.items():
                if pd.isna(year):
                    continue
                coverage_rows.append({"feature": feature, "year": int(year), "missing_pct": float(value)})
        coverage = pd.DataFrame(coverage_rows)
        feature_coverage_path = _write_support_csv(args, coverage, "feature_missingness_by_year.csv")
        flagged = coverage[coverage["missing_pct"] > args.max_feature_missing_pct] if not coverage.empty else coverage
        results.append(
            _result(
                "feature_coverage_over_time",
                "warning",
                flagged.empty,
                "no feature/year block exceeds missingness guard"
                if flagged.empty
                else f"{flagged.shape[0]} feature/year blocks exceed missingness guard",
                {
                    "flagged_blocks": _records(flagged.sort_values("missing_pct", ascending=False), 50),
                    "csv_path": feature_coverage_path,
                },
            )
        )
    else:
        results.append(_result("feature_coverage_over_time", "warning", False, "rebalance_date is missing"))

    sector_features = [
        feature
        for feature in feature_cols
        if feature.endswith("_sector_percentile") or feature.endswith("_sector_zscore")
    ]
    if sector_features and {"query_id", "rebalance_date"}.issubset(df.columns):
        periods = unique_query_periods(df, query_col="query_id", date_col="rebalance_date")
        early_queries = periods["query_id"].astype(str).head(args.min_train_queries).tolist()
        early = df[df["query_id"].astype(str).isin(early_queries)]
        density = early[sector_features].notna().mean().sort_values()
        low_density = density[density < args.min_sector_relative_density]
        results.append(
            _result(
                "sector_relative_density",
                "warning",
                low_density.empty,
                "sector-relative features are dense enough in earliest training window"
                if low_density.empty
                else f"{low_density.shape[0]} sector-relative features are sparse in earliest training window",
                {
                    "early_query_count": int(len(early_queries)),
                    "min_density": _float_or_none(density.min()) if not density.empty else None,
                    "threshold": args.min_sector_relative_density,
                    "low_density_features": {str(k): _float_or_none(v) for k, v in low_density.items()},
                },
            )
        )
    else:
        results.append(_result("sector_relative_density", "warning", True, "no sector-relative feature density check needed"))
    return results


def _sector_checks(df: pd.DataFrame, args: argparse.Namespace) -> list[dict[str, Any]]:
    if "sector" not in df.columns:
        return [_result("unknown_sector_share", "blocking" if args.full_sectors_expected else "warning", False, "sector column is missing")]
    sector = df["sector"].fillna("Unknown").astype(str).str.strip()
    unknown = sector.eq("") | sector.str.lower().isin({"unknown", "none", "nan", "<na>"})
    unknown_pct = float(unknown.mean() * 100.0)
    severity = "blocking" if args.full_sectors_expected else "warning"
    unknown_passed = unknown_pct < args.max_unknown_sector_pct
    results = [
        _result(
            "unknown_sector_share",
            severity,
            unknown_passed,
            f"Unknown sector share is {unknown_pct:.3f}%",
            {
                "unknown_sector_pct": unknown_pct,
                "threshold": args.max_unknown_sector_pct,
                "full_sectors_expected": bool(args.full_sectors_expected),
                "sector_counts": {str(k): int(v) for k, v in sector.value_counts().to_dict().items()},
            },
        )
    ]
    if {"rebalance_date", "sector"}.issubset(df.columns):
        group_sizes = (
            df.assign(_sector=sector)
            .groupby(["rebalance_date", "_sector"], dropna=False)
            .size()
            .rename("peer_count")
            .reset_index()
        )
        small = group_sizes[group_sizes["peer_count"] < args.min_sector_peers]
        results.append(
            _result(
                "sector_group_sizes",
                "warning",
                small.empty,
                "all date/sector peer groups meet minimum size"
                if small.empty
                else f"{small.shape[0]} date/sector groups have fewer than {args.min_sector_peers} peers",
                {
                    "min_sector_peers": args.min_sector_peers,
                    "small_group_count": int(small.shape[0]),
                    "small_groups": _records(small.sort_values("peer_count"), 50),
                },
            )
        )
    return results


def _mrf_unadjusted_canary(args: argparse.Namespace, stores: StoreBundle) -> dict[str, Any]:
    if args.skip_store_checks:
        return _result("mrf_unadjusted_canary", "blocking", True, "skipped by --skip-store-checks")
    if stores.price_store is None:
        return _result("mrf_unadjusted_canary", "blocking", False, "price store is unavailable", {"store_load_errors": stores.load_errors or {}})
    frame = stores.price_store.frame
    if "adj_factor" not in frame.columns:
        return _result("mrf_unadjusted_canary", "blocking", False, "price store has no adj_factor column")
    symbol_col = "nse_symbol" if "nse_symbol" in frame.columns else "ticker"
    mrf = frame[frame[symbol_col].astype(str).str.upper().isin({"MRF", "MRF.NS"})]
    if mrf.empty:
        return _result("mrf_unadjusted_canary", "blocking", False, "MRF rows were not found in the price store")
    factors = pd.to_numeric(mrf["adj_factor"], errors="coerce").dropna()
    max_abs_diff = float((factors - 1.0).abs().max()) if not factors.empty else math.inf
    passed = not factors.empty and max_abs_diff <= args.adjustment_factor_tolerance
    return _result(
        "mrf_unadjusted_canary",
        "blocking",
        passed,
        f"MRF max abs(adj_factor - 1) is {max_abs_diff:.8f}",
        {
            "rows": int(mrf.shape[0]),
            "non_null_factor_rows": int(factors.shape[0]),
            "max_abs_diff": _float_or_none(max_abs_diff),
            "tolerance": args.adjustment_factor_tolerance,
        },
    )


def _known_split_continuity(args: argparse.Namespace, stores: StoreBundle) -> dict[str, Any]:
    if args.skip_store_checks:
        return _result("known_split_continuity", "warning", True, "skipped by --skip-store-checks")
    if stores.price_store is None:
        return _result("known_split_continuity", "warning", False, "price store is unavailable", {"store_load_errors": stores.load_errors or {}})
    rows = []
    for fixture in args.split_fixture:
        parts = fixture.split(":")
        if len(parts) != 2:
            rows.append({"fixture": fixture, "checked": False, "reason": "expected TICKER:YYYY-MM-DD"})
            continue
        ticker, date_text = parts
        split_date = pd.Timestamp(date_text)
        series = stores.price_store.price_series(ticker.strip())
        before = series[series.index < split_date].tail(1)
        after = series[series.index >= split_date].head(1)
        if before.empty or after.empty:
            rows.append({"fixture": fixture, "checked": False, "reason": "missing before/after prices"})
            continue
        before_value = float(before.iloc[0])
        after_value = float(after.iloc[0])
        gap = abs(after_value / before_value - 1.0) if before_value > 0 else math.inf
        rows.append(
            {
                "fixture": fixture,
                "checked": True,
                "ticker": ticker.strip(),
                "split_date": split_date,
                "before_date": before.index[0],
                "after_date": after.index[0],
                "before_adj_close": before_value,
                "after_adj_close": after_value,
                "continuity_gap": gap,
            }
        )
    frame = pd.DataFrame(rows)
    checked = frame[frame.get("checked", False).eq(True)] if not frame.empty else frame
    failed = checked[checked["continuity_gap"] > args.split_continuity_max_gap] if not checked.empty else checked
    passed = not checked.empty and failed.empty
    return _result(
        "known_split_continuity",
        "warning",
        passed,
        f"checked {len(checked)} split fixture(s); {len(failed)} exceeded continuity tolerance",
        {
            "fixtures": args.split_fixture,
            "checked": int(len(checked)),
            "failed": int(len(failed)),
            "max_allowed_gap": args.split_continuity_max_gap,
            "rows": _records(frame),
        },
    )


def _benchmark_window_coverage(df: pd.DataFrame, args: argparse.Namespace, stores: StoreBundle) -> dict[str, Any]:
    if args.skip_store_checks:
        return _result("benchmark_window_coverage", "blocking", True, "skipped by --skip-store-checks")
    if stores.benchmark_store is None:
        return _result("benchmark_window_coverage", "blocking", False, "benchmark store is unavailable", {"store_load_errors": stores.load_errors or {}})
    if "rebalance_date" not in df.columns:
        return _result("benchmark_window_coverage", "blocking", False, "rebalance_date is missing")
    dates = pd.Series(pd.to_datetime(df["rebalance_date"], errors="coerce").dropna().unique()).sort_values()
    missing = []
    for rebalance_date in dates:
        for name, observations in (("6m", args.label_6m_observations), ("12m", args.label_12m_observations)):
            bench_ret, start, end = stores.benchmark_store.forward_return(pd.Timestamp(rebalance_date), observations)
            if pd.isna(bench_ret) or start is None or end is None:
                missing.append({"rebalance_date": rebalance_date, "horizon": name})
    passed = not missing
    return _result(
        "benchmark_window_coverage",
        "blocking",
        passed,
        "all labelled rebalance dates have 6m/12m benchmark windows"
        if passed
        else f"{len(missing)} benchmark windows are missing",
        {
            "rebalance_dates_checked": int(len(dates)),
            "missing_windows": _records(pd.DataFrame(missing), 50),
            "benchmark_name": stores.benchmark_store.benchmark_name,
        },
    )


def _readiness_gate_summary(df: pd.DataFrame, feature_cols: list[str], args: argparse.Namespace) -> dict[str, Any]:
    metrics: dict[str, Any] = {}
    passed_items: dict[str, bool] = {}
    if "rebalance_date" in df.columns:
        dates = pd.to_datetime(df["rebalance_date"], errors="coerce").dropna()
        first = dates.min() if not dates.empty else None
        last = dates.max() if not dates.empty else None
        span_years = float((last - first).days / 365.25) if first is not None and last is not None else 0.0
    else:
        span_years = 0.0
    query_count = int(df["query_id"].nunique()) if "query_id" in df.columns else 0
    label_null_pct = float(pd.to_numeric(df[args.label_col], errors="coerce").isna().mean() * 100.0) if args.label_col in df.columns else 100.0
    unknown_pct = 100.0
    if "sector" in df.columns:
        sector = df["sector"].fillna("Unknown").astype(str).str.strip().str.lower()
        unknown_pct = float(sector.isin({"", "unknown", "none", "nan", "<na>"}).mean() * 100.0)

    try:
        periods = unique_query_periods(df, query_col=args.query_col, date_col=args.date_col)
        folds = build_walk_forward_folds(
            periods,
            query_col=args.query_col,
            min_train_queries=args.min_train_queries,
            val_queries=args.val_queries,
            test_queries=args.test_queries,
            step_queries=args.step_queries,
            purge_queries=args.purge_queries,
        )
        fold_count = len(folds)
        wf_error = ""
    except Exception as exc:
        fold_count = 0
        wf_error = str(exc)

    metrics.update(
        {
            "query_count": query_count,
            "span_years": round(span_years, 3),
            "feature_count": len(feature_cols),
            "label_null_pct": label_null_pct,
            "unknown_sector_pct": unknown_pct,
            "walk_forward_fold_count": fold_count,
            "walk_forward_error": wf_error,
            "thresholds": {
                "min_query_count": args.min_query_count,
                "min_rebalance_years": args.min_rebalance_years,
                "min_features": args.min_features,
                "max_label_null_pct": args.max_label_null_pct,
                "max_unknown_sector_pct": args.max_unknown_sector_pct,
                "min_walk_forward_folds": args.min_walk_forward_folds,
            },
        }
    )
    passed_items["query_count"] = query_count >= args.min_query_count
    passed_items["span_years"] = span_years >= args.min_rebalance_years
    passed_items["feature_count"] = len(feature_cols) >= args.min_features
    passed_items["label_null_pct"] = label_null_pct < args.max_label_null_pct
    passed_items["unknown_sector_pct"] = unknown_pct < args.max_unknown_sector_pct
    passed_items["walk_forward_fold_count"] = fold_count >= args.min_walk_forward_folds
    metrics["passed_items"] = passed_items
    passed = all(passed_items.values())
    return _result(
        "readiness_gate_summary",
        "warning",
        passed,
        "phase readiness thresholds are satisfied"
        if passed
        else "one or more phase readiness thresholds are not yet satisfied",
        metrics,
    )


def evaluate_panel(args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    panel_path = Path(args.panel)
    df = _read_panel(panel_path)
    if args.date_col in df.columns:
        df[args.date_col] = pd.to_datetime(df[args.date_col], errors="coerce")
    if args.query_col in df.columns:
        df[args.query_col] = df[args.query_col].astype(str)

    feature_cols = infer_feature_columns(df)
    stores = _load_stores(df, args)
    results: list[dict[str, Any]] = []
    results.append(_required_columns_present(df))
    results.append(_dtypes_valid(df, feature_cols))
    results.append(_no_duplicate_query_ticker(df))
    results.append(_query_id_consistency(df))
    results.append(_market_is_in(df))
    results.extend(_query_structure(df, args))
    results.extend(_label_checks(df, args))
    results.append(_label_monotonicity_vs_forward_return(df, args, stores))
    results.extend(_leakage_checks(df, feature_cols, args))
    results.append(_membership_point_in_time(df, args, stores))
    results.extend(_feature_checks(df, feature_cols, args))
    results.extend(_sector_checks(df, args))
    results.append(_mrf_unadjusted_canary(args, stores))
    results.append(_known_split_continuity(args, stores))
    results.append(_benchmark_window_coverage(df, args, stores))
    results.append(_readiness_gate_summary(df, feature_cols, args))

    blocking_failures = [result for result in results if result["severity"] == "blocking" and not result["passed"]]
    warning_failures = [result for result in results if result["severity"] == "warning" and not result["passed"]]
    report = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "panel": str(panel_path),
        "shape": {"rows": int(df.shape[0]), "columns": int(df.shape[1])},
        "label_col": args.label_col,
        "query_col": args.query_col,
        "date_col": args.date_col,
        "feature_count": int(len(feature_cols)),
        "feature_columns": feature_cols,
        "store_paths": {
            "price_store": args.price_store,
            "benchmark_store": args.benchmark_store,
            "membership_store": args.membership_store,
            "benchmark_name": _resolve_benchmark_name(df, args),
            "skip_store_checks": bool(args.skip_store_checks),
        },
        "summary": {
            "blocking_failures": len(blocking_failures),
            "warning_failures": len(warning_failures),
            "passed": not blocking_failures,
        },
        "results": results,
    }
    exit_code = 1 if args.fail_on_blocking and blocking_failures else 0
    return report, exit_code


def _print_console_summary(report: dict[str, Any]) -> None:
    summary = report["summary"]
    status = "PASS" if summary["blocking_failures"] == 0 else "FAIL"
    print(f"India dataset evaluation: {status}")
    print(f"panel: {report['panel']}")
    print(f"rows: {report['shape']['rows']}  columns: {report['shape']['columns']}  features: {report['feature_count']}")
    print(f"blocking_failures: {summary['blocking_failures']}  warning_failures: {summary['warning_failures']}")
    print("")
    print(f"{'status':<7} {'severity':<9} {'check':<38} detail")
    print("-" * 95)
    for result in report["results"]:
        status = "PASS" if result["passed"] else "FAIL"
        print(f"{status:<7} {result['severity']:<9} {result['name']:<38} {result['detail']}")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Evaluate India LambdaMART dataset quality/readiness.")
    parser.add_argument("--panel", default=DEFAULT_PANEL, help="Raw or split India LambdaMART panel")
    parser.add_argument("--price-store", default=DEFAULT_PRICE_STORE, help="Bhavcopy price store parquet/csv")
    parser.add_argument("--benchmark-store", default=DEFAULT_BENCHMARK_STORE, help="Benchmark levels store parquet/csv")
    parser.add_argument("--membership-store", default=DEFAULT_MEMBERSHIP_STORE, help="PIT membership store parquet/csv")
    parser.add_argument("--benchmark-name", default="auto", help="Benchmark name, or auto from panel benchmark_name")
    parser.add_argument("--output-json", default=f"{DEFAULT_OUTPUT_DIR}/eval_report.json")
    parser.add_argument("--output-dir", default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--no-supporting-outputs", action="store_true", help="Do not write supporting CSV files")
    parser.add_argument("--fail-on-blocking", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--skip-store-checks", action="store_true", help="Skip price/benchmark/membership-backed checks")
    parser.add_argument("--label-col", default="label_12m_excess")
    parser.add_argument("--query-col", default="query_id")
    parser.add_argument("--date-col", default="rebalance_date")
    parser.add_argument("--min-query-count", type=int, default=30)
    parser.add_argument("--min-query-size", type=int, default=50)
    parser.add_argument("--query-dropout-ratio", type=float, default=0.60)
    parser.add_argument("--year-sparse-ratio", type=float, default=0.60)
    parser.add_argument("--max-label-null-pct", type=float, default=5.0)
    parser.add_argument("--extreme-label-abs-threshold", type=float, default=2.0)
    parser.add_argument("--top-extreme-rows", type=int, default=50)
    parser.add_argument("--winsorize-quantile", type=float, default=0.01)
    parser.add_argument("--min-outperform-base-rate", type=float, default=0.30)
    parser.add_argument("--max-outperform-base-rate", type=float, default=0.70)
    parser.add_argument("--max-abs-feature-label-corr", type=float, default=0.25)
    parser.add_argument("--max-feature-missing-pct", type=float, default=50.0)
    parser.add_argument("--min-sector-relative-density", type=float, default=0.50)
    parser.add_argument("--full-sectors-expected", action="store_true")
    parser.add_argument("--max-unknown-sector-pct", type=float, default=20.0)
    parser.add_argument("--min-sector-peers", type=int, default=5)
    parser.add_argument("--label-recompute-sample-size", type=int, default=200)
    parser.add_argument("--label-recompute-tolerance", type=float, default=1e-5)
    parser.add_argument("--label-6m-observations", type=int, default=126)
    parser.add_argument("--label-12m-observations", type=int, default=252)
    parser.add_argument("--membership-sample-size", type=int, default=200)
    parser.add_argument("--max-membership-miss-rate", type=float, default=0.01)
    parser.add_argument("--adjustment-factor-tolerance", type=float, default=1e-6)
    parser.add_argument(
        "--split-fixture",
        action="append",
        default=["RELIANCE.NS:2017-09-07"],
        help="Known split fixture as TICKER:YYYY-MM-DD. Can be repeated.",
    )
    parser.add_argument("--split-continuity-max-gap", type=float, default=0.25)
    parser.add_argument("--min-features", type=int, default=20)
    parser.add_argument("--min-rebalance-years", type=float, default=15.0)
    parser.add_argument("--min-walk-forward-folds", type=int, default=5)
    parser.add_argument("--min-train-queries", type=int, default=16)
    parser.add_argument("--val-queries", type=int, default=4)
    parser.add_argument("--test-queries", type=int, default=4)
    parser.add_argument("--step-queries", type=int, default=4)
    parser.add_argument("--purge-queries", type=int, default=3)
    parser.add_argument("--random-seed", type=int, default=42)
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    report, exit_code = evaluate_panel(args)
    _print_console_summary(report)
    if args.output_json:
        output_path = Path(args.output_json)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2, default=_json_default) + "\n", encoding="utf-8")
        print(f"\nJSON report: {output_path}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
