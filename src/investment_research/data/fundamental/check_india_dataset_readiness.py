"""Assess local India dataset readiness across collected artifacts.

This is an offline checker. It does not call providers; it inspects the files
already present in the workspace and separates raw data availability from
LambdaMART training readiness.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import zipfile
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from investment_research.platform.paths import INDIA_DATASETS_ROOT, REPORT_ARTIFACTS_ROOT, WORKTREE_ROOT

try:
    from investment_research.models.fundamental.lambdamart_common import (
        infer_feature_columns,
        validate_query_integrity,
    )
except ModuleNotFoundError:
    project_root = Path(__file__).resolve().parents[4]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))
    from investment_research.models.fundamental.lambdamart_common import (
        infer_feature_columns,
        validate_query_integrity,
    )


MISSING_TEXT_MARKERS = {"", "none", "null", "nan", "nat", "<na>"}
LABEL_COLUMNS = (
    "label_12m_excess",
    "label_6m_excess",
    "label_blended_6m12m_excess",
    "label_12m_excess_sector_demeaned",
    "label_blended_6m12m_excess_sector_demeaned",
)
IDENTITY_COLUMNS = ("rebalance_date", "ticker", "market", "sector", "query_id")
MONTHS = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}

RAW_BHAVCOPY_REQUIREMENTS = {
    "symbol": ("SYMBOL",),
    "date": ("TIMESTAMP", "DATE", "TRADE_DATE", "DATE1"),
    "open": ("OPEN", "OPEN_PRICE"),
    "high": ("HIGH", "HIGH_PRICE"),
    "low": ("LOW", "LOW_PRICE"),
    "close": ("CLOSE", "CLOSE_PRICE", "LAST_PRICE"),
}


def _json_default(value: Any) -> Any:
    if isinstance(value, (pd.Timestamp, np.datetime64)):
        return pd.Timestamp(value).isoformat()
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        if math.isnan(float(value)):
            return None
        return float(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.resolve().relative_to(root.resolve()))
    except ValueError:
        return str(path)


def _safe_pct(numerator: float, denominator: float) -> float:
    if denominator == 0:
        return 0.0
    return float(numerator) * 100.0 / float(denominator)


def _safe_read_json(path: Path) -> dict[str, Any]:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"_read_error": str(exc)}


def _read_table(path: Path) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        return pd.read_parquet(path)
    if suffix in {".csv", ".txt"}:
        return pd.read_csv(path)
    raise ValueError(f"Unsupported table format: {path}")


def _normalize_text_nulls(series: pd.Series) -> pd.Series:
    if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
        text = series.astype("string").str.strip().str.lower()
        return series.where(~text.isin(MISSING_TEXT_MARKERS), pd.NA)
    return series


def _critical_missing_summary(frame: pd.DataFrame, columns: Iterable[str]) -> dict[str, Any]:
    usable_columns = [column for column in columns if column in frame.columns]
    if not usable_columns:
        return {"rows_with_missing_critical": len(frame), "by_column": {}}
    working = frame[usable_columns].copy()
    for column in usable_columns:
        working[column] = _normalize_text_nulls(working[column])
    mask = working.isna()
    return {
        "rows_with_missing_critical": int(mask.any(axis=1).sum()),
        "by_column": {column: int(mask[column].sum()) for column in usable_columns},
    }


def _series_date_summary(values: pd.Series) -> dict[str, Any]:
    dates = pd.to_datetime(values, errors="coerce").dropna()
    if dates.empty:
        return {
            "available": False,
            "unique_dates": 0,
            "first_date": None,
            "last_date": None,
            "span_years": 0.0,
        }
    unique_dates = pd.Series(pd.to_datetime(dates.unique())).sort_values()
    first = pd.Timestamp(unique_dates.iloc[0])
    last = pd.Timestamp(unique_dates.iloc[-1])
    span_years = (last - first).days / 365.25
    return {
        "available": True,
        "unique_dates": int(unique_dates.shape[0]),
        "first_date": first.date().isoformat(),
        "last_date": last.date().isoformat(),
        "span_years": round(float(span_years), 3),
    }


def _date_from_bhavcopy_name(name: str) -> date | None:
    match = re.search(r"cm(?P<day>\d{2})(?P<mon>[A-Za-z]{3})(?P<year>\d{4})bhav\.csv(?:\.zip)?$", name)
    if not match:
        return None
    mon = MONTHS.get(match.group("mon").upper())
    if not mon:
        return None
    try:
        return date(int(match.group("year")), mon, int(match.group("day")))
    except ValueError:
        return None


def _date_from_sec_bhavdata_name(name: str) -> date | None:
    match = re.search(r"sec_bhavdata_full_(?P<day>\d{2})(?P<mon>\d{2})(?P<year>\d{4})\.csv$", name)
    if not match:
        return None
    try:
        return date(int(match.group("year")), int(match.group("mon")), int(match.group("day")))
    except ValueError:
        return None


def _date_from_generic_name(name: str) -> date | None:
    for pattern in (
        r"(?P<year>20\d{2})[-_](?P<mon>\d{2})[-_](?P<day>\d{2})",
        r"(?P<day>\d{2})(?P<mon>\d{2})(?P<year>20\d{2})",
    ):
        match = re.search(pattern, name)
        if not match:
            continue
        try:
            return date(int(match.group("year")), int(match.group("mon")), int(match.group("day")))
        except ValueError:
            continue
    return None


def _date_from_file_name(path: Path, kind: str) -> date | None:
    name = path.name
    if kind == "raw_bhavcopy":
        return _date_from_bhavcopy_name(name)
    if kind == "raw_sec_bhavdata":
        return _date_from_sec_bhavdata_name(name)
    return _date_from_bhavcopy_name(name) or _date_from_sec_bhavdata_name(name) or _date_from_generic_name(name)


def _column_lookup(columns: Iterable[Any]) -> dict[str, str]:
    return {str(column).strip().upper(): str(column) for column in columns}


def _missing_requirement_groups(columns: Iterable[Any], requirements: dict[str, tuple[str, ...]]) -> list[str]:
    lookup = _column_lookup(columns)
    missing = []
    for group_name, candidates in requirements.items():
        if not any(candidate.upper() in lookup for candidate in candidates):
            missing.append(group_name)
    return missing


def _read_csv_or_zip_sample(path: Path, rows: int) -> pd.DataFrame:
    suffix = path.suffix.lower()
    if suffix == ".zip":
        with zipfile.ZipFile(path) as archive:
            csv_name = next((name for name in archive.namelist() if name.lower().endswith(".csv")), "")
            if not csv_name:
                raise ValueError("zip contains no CSV file")
            with archive.open(csv_name) as handle:
                return pd.read_csv(handle, nrows=rows)
    return pd.read_csv(path, nrows=rows)


def _select_sample_files(files_with_dates: list[tuple[Path, date | None]], per_year: int) -> list[Path]:
    if per_year == 0:
        return [path for path, _ in files_with_dates]
    grouped: dict[int, list[Path]] = defaultdict(list)
    undated: list[Path] = []
    for path, parsed_date in files_with_dates:
        if parsed_date:
            grouped[parsed_date.year].append(path)
        else:
            undated.append(path)

    selected = []
    for year in sorted(grouped):
        paths = sorted(grouped[year])
        if len(paths) <= per_year:
            selected.extend(paths)
            continue
        indexes = np.linspace(0, len(paths) - 1, num=per_year, dtype=int)
        selected.extend(paths[int(index)] for index in indexes)
    selected.extend(sorted(undated)[:per_year])
    return selected


def analyze_raw_file_collection(
    path: Path,
    root: Path,
    kind: str,
    args: argparse.Namespace,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "path": _rel(path, root),
        "exists": path.exists(),
        "kind": kind,
    }
    if not path.exists():
        return report
    files = sorted(
        item
        for item in path.rglob("*")
        if item.is_file() and item.suffix.lower() in {".csv", ".zip"}
    )
    files_with_dates = [(item, _date_from_file_name(item, kind)) for item in files]
    parsed_dates = [parsed_date for _, parsed_date in files_with_dates if parsed_date]
    date_counts = Counter(parsed_dates)
    suffix_counts = Counter(item.suffix.lower() for item in files)
    zero_size = [item for item in files if item.stat().st_size == 0]
    future_files = [
        item
        for item, parsed_date in files_with_dates
        if parsed_date and parsed_date > args.as_of_date
    ]
    invalid_dated = [item for item, parsed_date in files_with_dates if parsed_date is None]

    years = Counter(parsed_date.year for parsed_date in parsed_dates)
    date_summary = _series_date_summary(pd.Series(parsed_dates))
    if parsed_dates:
        first = min(parsed_dates)
        last = max(parsed_dates)
        expected_business_days = int(len(pd.bdate_range(first, last)))
        observed_business_day_pct = _safe_pct(len(set(parsed_dates)), expected_business_days)
    else:
        expected_business_days = 0
        observed_business_day_pct = 0.0

    sample_files = _select_sample_files(files_with_dates, args.raw_sample_per_year)
    parse_errors = {}
    missing_requirements = {}
    sampled_rows = 0
    sampled_symbols: set[str] = set()
    sampled_columns: dict[str, list[str]] = {}
    for sample_path in sample_files:
        try:
            frame = _read_csv_or_zip_sample(sample_path, args.raw_sample_rows)
        except Exception as exc:
            parse_errors[_rel(sample_path, root)] = str(exc)
            continue
        sampled_rows += int(len(frame))
        sampled_columns[_rel(sample_path, root)] = [str(column) for column in frame.columns]
        missing = _missing_requirement_groups(frame.columns, RAW_BHAVCOPY_REQUIREMENTS)
        if missing:
            missing_requirements[_rel(sample_path, root)] = missing
        lookup = _column_lookup(frame.columns)
        symbol_col = lookup.get("SYMBOL")
        if symbol_col:
            sampled_symbols.update(
                str(value).strip().upper()
                for value in frame[symbol_col].dropna().tolist()
                if str(value).strip()
            )

    report.update(
        {
            "file_count": int(len(files)),
            "total_bytes": int(sum(item.stat().st_size for item in files)),
            "suffix_counts": dict(sorted(suffix_counts.items())),
            "date_summary": date_summary,
            "expected_business_days_in_range": expected_business_days,
            "observed_business_day_pct_in_range": round(float(observed_business_day_pct), 2),
            "files_per_year": {str(year): int(years[year]) for year in sorted(years)},
            "duplicate_file_dates": {
                parsed_date.isoformat(): int(count)
                for parsed_date, count in sorted(date_counts.items())
                if count > 1
            },
            "invalid_date_filename_count": int(len(invalid_dated)),
            "invalid_date_filename_examples": [_rel(item, root) for item in invalid_dated[:10]],
            "zero_size_file_count": int(len(zero_size)),
            "zero_size_file_examples": [_rel(item, root) for item in zero_size[:10]],
            "future_dated_file_count": int(len(future_files)),
            "future_dated_file_examples": [_rel(item, root) for item in future_files[:10]],
            "schema_sample": {
                "sampled_file_count": int(len(sample_files)),
                "sampled_rows": int(sampled_rows),
                "sampled_unique_symbols": int(len(sampled_symbols)),
                "parse_error_count": int(len(parse_errors)),
                "parse_errors": dict(list(parse_errors.items())[:20]),
                "missing_requirement_count": int(len(missing_requirements)),
                "missing_requirements": dict(list(missing_requirements.items())[:20]),
                "example_columns": dict(list(sampled_columns.items())[:5]),
            },
        }
    )
    return report


def _load_lambdamart_frames(path: Path, root: Path) -> tuple[list[dict[str, Any]], pd.DataFrame, list[str]]:
    files = []
    for name in ("lambdamart_raw_IN.parquet", "lambdamart_train.parquet", "lambdamart_val.parquet", "lambdamart_test.parquet"):
        candidate = path / name
        if candidate.exists():
            files.append(candidate)
    file_reports = []
    frames = []
    errors = []
    use_raw_only = any(item.name == "lambdamart_raw_IN.parquet" for item in files)
    for file_path in files:
        split = file_path.stem.replace("lambdamart_", "")
        try:
            frame = pd.read_parquet(file_path)
        except Exception as exc:
            errors.append(f"{_rel(file_path, root)}: {exc}")
            continue
        file_reports.append(
            {
                "path": _rel(file_path, root),
                "split": split,
                "rows": int(frame.shape[0]),
                "columns": int(frame.shape[1]),
            }
        )
        if use_raw_only and split != "raw_IN":
            continue
        frame = frame.copy()
        frame["_source_split"] = split
        frame["_source_file"] = _rel(file_path, root)
        frames.append(frame)
    if not frames:
        return file_reports, pd.DataFrame(), errors
    return file_reports, pd.concat(frames, ignore_index=True), errors


def _label_summary(frame: pd.DataFrame) -> dict[str, Any]:
    summary = {}
    for column in LABEL_COLUMNS:
        if column not in frame.columns:
            summary[column] = {"available": False}
            continue
        values = pd.to_numeric(frame[column], errors="coerce")
        summary[column] = {
            "available": True,
            "non_null_rows": int(values.notna().sum()),
            "null_pct": round(float(values.isna().mean() * 100.0), 3),
            "min": float(values.min()) if values.notna().any() else None,
            "max": float(values.max()) if values.notna().any() else None,
            "mean": float(values.mean()) if values.notna().any() else None,
        }
    return summary


def _feature_summary(frame: pd.DataFrame) -> dict[str, Any]:
    try:
        feature_cols = infer_feature_columns(frame)
    except Exception:
        excluded = set(IDENTITY_COLUMNS) | set(LABEL_COLUMNS) | {"_source_split", "_source_file"}
        feature_cols = [
            column
            for column in frame.columns
            if column not in excluded and pd.api.types.is_numeric_dtype(frame[column])
        ]
    if not feature_cols:
        return {
            "feature_count": 0,
            "all_null_features": [],
            "constant_features": [],
            "high_missing_features_top_20": {},
        }
    values = frame[feature_cols]
    null_pct = (values.isna().mean() * 100.0).sort_values(ascending=False)
    nunique = values.nunique(dropna=True)
    high_missing = null_pct[null_pct >= 80.0].head(20)
    return {
        "feature_count": int(len(feature_cols)),
        "all_null_features": sorted(values.columns[values.isna().all()].tolist()),
        "constant_features": sorted(nunique[nunique <= 1].index.tolist()),
        "high_missing_features_top_20": {key: round(float(value), 3) for key, value in high_missing.items()},
    }


def _query_size_summary(frame: pd.DataFrame, query_col: str) -> dict[str, Any]:
    if query_col not in frame.columns or frame.empty:
        return {"available": False}
    sizes = frame.groupby(query_col, sort=False).size()
    if sizes.empty:
        return {"available": False}
    return {
        "available": True,
        "query_count": int(sizes.shape[0]),
        "min_query_size": int(sizes.min()),
        "median_query_size": float(sizes.median()),
        "max_query_size": int(sizes.max()),
        "small_query_count_lt_2": int((sizes < 2).sum()),
        "small_query_count_lt_50": int((sizes < 50).sum()),
        "smallest_queries": {str(key): int(value) for key, value in sizes.sort_values().head(10).items()},
    }


def _date_query_consistency(frame: pd.DataFrame) -> dict[str, Any]:
    if "query_id" not in frame.columns or "rebalance_date" not in frame.columns or frame.empty:
        return {"available": False}
    query_dates = frame[["query_id", "rebalance_date"]].copy()
    query_dates["rebalance_date"] = pd.to_datetime(query_dates["rebalance_date"], errors="coerce")
    query_dates = query_dates.dropna().drop_duplicates()
    dates_per_query = query_dates.groupby("query_id")["rebalance_date"].nunique()
    query_per_date = query_dates.groupby("rebalance_date")["query_id"].nunique()
    return {
        "available": True,
        "queries_with_multiple_dates": int((dates_per_query > 1).sum()),
        "dates_with_multiple_queries": int((query_per_date > 1).sum()),
    }


def _split_summary(frame: pd.DataFrame) -> dict[str, Any]:
    if "_source_split" not in frame.columns or frame.empty:
        return {"available": False}
    summary = {}
    for split, group in frame.groupby("_source_split", sort=False):
        dates = pd.to_datetime(group.get("rebalance_date", pd.Series(dtype=object)), errors="coerce")
        summary[str(split)] = {
            "rows": int(len(group)),
            "unique_tickers": int(group["ticker"].nunique()) if "ticker" in group.columns else 0,
            "unique_queries": int(group["query_id"].nunique()) if "query_id" in group.columns else 0,
            "first_rebalance_date": dates.min().date().isoformat() if dates.notna().any() else None,
            "last_rebalance_date": dates.max().date().isoformat() if dates.notna().any() else None,
        }
    return {"available": True, "splits": summary}


def _walk_forward_artifacts(path: Path, root: Path) -> dict[str, Any]:
    wf_dir = path / "walk_forward_artifacts"
    summary_path = wf_dir / "walk_forward_summary.json"
    report = {
        "exists": wf_dir.exists(),
        "path": _rel(wf_dir, root),
        "summary_exists": summary_path.exists(),
    }
    if summary_path.exists():
        payload = _safe_read_json(summary_path)
        report.update(
            {
                "fold_count": payload.get("fold_count"),
                "query_count": payload.get("query_count"),
                "average_oos_metrics": payload.get("average_oos_metrics", {}),
                "fold_config": payload.get("fold_config", {}),
                "summary_read_error": payload.get("_read_error", ""),
            }
        )
    return report


def analyze_lambdamart_dir(path: Path, root: Path, args: argparse.Namespace) -> dict[str, Any]:
    report: dict[str, Any] = {
        "path": _rel(path, root),
        "exists": path.exists(),
        "kind": "lambdamart_panel",
    }
    if not path.exists():
        return report

    file_reports, frame, errors = _load_lambdamart_frames(path, root)
    report["files"] = file_reports
    report["load_errors"] = errors
    if frame.empty:
        report["available"] = False
        report["readiness"] = {
            "structural_smoke_ready": False,
            "final_training_ready": False,
            "failures": ["no LambdaMART parquet files found or all files failed to load"],
        }
        report["walk_forward_artifacts"] = _walk_forward_artifacts(path, root)
        return report

    if "rebalance_date" in frame.columns:
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"], errors="coerce")

    missing_columns = sorted(
        set(IDENTITY_COLUMNS + ("label_12m_excess",)) - set(frame.columns)
    )
    critical_columns = [column for column in IDENTITY_COLUMNS + ("label_12m_excess",) if column in frame.columns]
    date_summary = _series_date_summary(frame["rebalance_date"]) if "rebalance_date" in frame.columns else {"available": False}
    query_summary = _query_size_summary(frame, "query_id")
    split_summary = _split_summary(frame)
    label_summary = _label_summary(frame)
    feature_summary = _feature_summary(frame)

    ticker_count = int(frame["ticker"].nunique()) if "ticker" in frame.columns else 0
    sector_counts = frame["sector"].fillna("Unknown").astype(str).str.strip().replace("", "Unknown").value_counts() if "sector" in frame.columns else pd.Series(dtype=int)
    unknown_sector_rows = int(sector_counts.get("Unknown", 0))
    market_counts = frame["market"].astype(str).value_counts() if "market" in frame.columns else pd.Series(dtype=int)
    duplicate_query_ticker = 0
    if {"query_id", "ticker"}.issubset(frame.columns):
        duplicate_query_ticker = int(frame.duplicated(subset=["query_id", "ticker"]).sum())

    try:
        query_integrity = validate_query_integrity(frame, query_col="query_id")
    except Exception as exc:
        query_integrity = {"error": str(exc)}

    wf_report = _walk_forward_artifacts(path, root)
    failures = []
    smoke_failures = []

    if missing_columns:
        smoke_failures.append(f"missing required columns: {missing_columns}")
    if duplicate_query_ticker:
        smoke_failures.append(f"duplicate query/ticker rows: {duplicate_query_ticker}")
    if label_summary.get("label_12m_excess", {}).get("null_pct", 100.0) > args.max_label_null_pct:
        smoke_failures.append(
            f"label_12m_excess null pct exceeds {args.max_label_null_pct}%"
        )
    if feature_summary["feature_count"] < args.min_features:
        smoke_failures.append(
            f"only {feature_summary['feature_count']} features; minimum is {args.min_features}"
        )
    failures.extend(smoke_failures)

    if ticker_count < args.min_tickers:
        failures.append(f"only {ticker_count} unique tickers; minimum target is {args.min_tickers}")
    if query_summary.get("query_count", 0) < args.min_query_dates:
        failures.append(
            f"only {query_summary.get('query_count', 0)} query dates; minimum target is {args.min_query_dates}"
        )
    if date_summary.get("span_years", 0.0) < args.min_rebalance_years:
        failures.append(
            f"rebalance span is {date_summary.get('span_years', 0.0)} years; minimum target is {args.min_rebalance_years}"
        )
    unknown_sector_pct = _safe_pct(unknown_sector_rows, len(frame))
    if unknown_sector_pct > args.max_unknown_sector_pct:
        failures.append(
            f"Unknown sector rows are {unknown_sector_pct:.2f}%; maximum target is {args.max_unknown_sector_pct}%"
        )
    fold_count = int(wf_report.get("fold_count") or 0)
    if fold_count < args.min_walk_forward_folds:
        failures.append(
            f"only {fold_count} walk-forward folds; minimum target is {args.min_walk_forward_folds}"
        )

    report.update(
        {
            "available": True,
            "shape": {"rows": int(frame.shape[0]), "columns": int(frame.shape[1])},
            "missing_required_columns": missing_columns,
            "critical_missing": _critical_missing_summary(frame, critical_columns),
            "duplicate_query_ticker_rows": duplicate_query_ticker,
            "date_summary": date_summary,
            "date_query_consistency": _date_query_consistency(frame),
            "query_size_summary": query_summary,
            "query_integrity": query_integrity,
            "unique_tickers": ticker_count,
            "market_counts": {str(key): int(value) for key, value in market_counts.items()},
            "sector_counts": {str(key): int(value) for key, value in sector_counts.items()},
            "unknown_sector_rows": unknown_sector_rows,
            "unknown_sector_pct": round(float(unknown_sector_pct), 3),
            "label_summary": label_summary,
            "feature_summary": feature_summary,
            "split_summary": split_summary,
            "walk_forward_artifacts": wf_report,
            "readiness": {
                "structural_smoke_ready": not smoke_failures,
                "final_training_ready": not failures,
                "smoke_failures": smoke_failures,
                "failures": failures,
            },
        }
    )
    return report


def _table_basic_summary(path: Path, root: Path, required_columns: tuple[str, ...]) -> dict[str, Any]:
    report = {"path": _rel(path, root), "exists": path.exists()}
    if not path.exists():
        return report
    try:
        frame = _read_table(path)
    except Exception as exc:
        report["read_error"] = str(exc)
        return report
    missing = [column for column in required_columns if column not in frame.columns]
    report.update(
        {
            "rows": int(frame.shape[0]),
            "columns": int(frame.shape[1]),
            "missing_required_columns": missing,
            "column_names": [str(column) for column in frame.columns],
        }
    )
    return report


def analyze_bhavcopy_stores(path: Path, root: Path) -> dict[str, Any]:
    report: dict[str, Any] = {
        "path": _rel(path, root),
        "exists": path.exists(),
        "kind": "normalized_bhavcopy_stores",
    }
    if not path.exists():
        return report

    price_path = path / "bhavcopy_prices.parquet"
    membership_path = path / "pit_membership.parquet"
    benchmark_path = path / "benchmark_levels.parquet"
    corporate_action_path = path / "corporate_action_factors.parquet"
    manifest_path = path / "store_manifest.json"

    price_report = _table_basic_summary(price_path, root, ("date", "symbol", "open", "high", "low", "close"))
    if price_path.exists() and "read_error" not in price_report:
        frame = pd.read_parquet(price_path)
        if not frame.empty:
            frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
            for column in ("open", "high", "low", "close", "adj_close", "volume"):
                if column in frame.columns:
                    frame[column] = pd.to_numeric(frame[column], errors="coerce")
            duplicate_symbol_date = int(frame.duplicated(subset=["date", "symbol"]).sum()) if {"date", "symbol"}.issubset(frame.columns) else 0
            invalid_ohlc = 0
            if {"open", "high", "low", "close"}.issubset(frame.columns):
                invalid_ohlc = int(
                    (
                        (frame["low"] > frame["high"])
                        | (frame["open"] > frame["high"])
                        | (frame["open"] < frame["low"])
                        | (frame["close"] > frame["high"])
                        | (frame["close"] < frame["low"])
                    ).sum()
                )
            price_report.update(
                {
                    "date_summary": _series_date_summary(frame["date"]),
                    "unique_symbols": int(frame["symbol"].nunique()) if "symbol" in frame.columns else 0,
                    "duplicate_symbol_date_rows": duplicate_symbol_date,
                    "missing_close_rows": int(frame["close"].isna().sum()) if "close" in frame.columns else None,
                    "nonpositive_close_rows": int((frame["close"] <= 0).sum()) if "close" in frame.columns else None,
                    "nonpositive_volume_rows": int((frame["volume"] <= 0).sum()) if "volume" in frame.columns else None,
                    "invalid_ohlc_rows": invalid_ohlc,
                    "adj_close_non_null_pct": round(float(frame["adj_close"].notna().mean() * 100.0), 3) if "adj_close" in frame.columns else 0.0,
                }
            )

    membership_report = _table_basic_summary(membership_path, root, ("ticker", "sector"))
    if membership_path.exists() and "read_error" not in membership_report:
        frame = pd.read_parquet(membership_path)
        sector = frame["sector"].fillna("Unknown").astype(str).str.strip().replace("", "Unknown") if "sector" in frame.columns else pd.Series(dtype=object)
        membership_report.update(
            {
                "unique_tickers": int(frame["ticker"].nunique()) if "ticker" in frame.columns else 0,
                "unknown_sector_pct": round(float((sector.eq("Unknown")).mean() * 100.0), 3) if not sector.empty else 0.0,
                "duplicate_ticker_rows": int(frame.duplicated(subset=["ticker"]).sum()) if "ticker" in frame.columns else 0,
            }
        )

    benchmark_report = _table_basic_summary(benchmark_path, root, ("date", "benchmark", "level"))
    if benchmark_path.exists() and "read_error" not in benchmark_report:
        frame = pd.read_parquet(benchmark_path)
        if not frame.empty:
            frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
            frame["level"] = pd.to_numeric(frame["level"], errors="coerce")
            benchmark_report.update(
                {
                    "date_summary": _series_date_summary(frame["date"]),
                    "benchmarks": sorted(frame["benchmark"].dropna().astype(str).unique().tolist()) if "benchmark" in frame.columns else [],
                    "duplicate_benchmark_date_rows": int(frame.duplicated(subset=["date", "benchmark"]).sum()) if {"date", "benchmark"}.issubset(frame.columns) else 0,
                    "nonpositive_level_rows": int((frame["level"] <= 0).sum()) if "level" in frame.columns else None,
                }
            )

    report["stores"] = {
        "price": price_report,
        "membership": membership_report,
        "benchmark": benchmark_report,
        "corporate_actions": _table_basic_summary(corporate_action_path, root, ("date", "ticker", "adjustment_factor")),
    }
    report["manifest"] = _safe_read_json(manifest_path) if manifest_path.exists() else {"exists": False, "path": _rel(manifest_path, root)}
    report["templates"] = sorted(_rel(item, root) for item in path.glob("*.template.csv"))
    return report


def _csv_row_count(path: Path) -> dict[str, Any]:
    report = {"path": str(path), "exists": path.exists()}
    if not path.exists():
        return report
    try:
        frame = pd.read_csv(path)
    except Exception as exc:
        report["read_error"] = str(exc)
        return report
    report.update({"rows": int(len(frame)), "columns": int(frame.shape[1])})
    return report


def analyze_provider_reports(root: Path) -> dict[str, Any]:
    providers = {}
    items = {
        "alpha_yfinance_sample": (
            root / "india_provider_coverage_50" / "india_provider_coverage_summary.json",
            root / "india_provider_coverage_50" / "india_provider_coverage.csv",
        ),
        "fmp": (
            root / "india_fmp_coverage" / "india_fmp_coverage_summary.json",
            root / "india_fmp_coverage" / "india_fmp_coverage.csv",
        ),
        "nsetools": (
            root / "india_nsetools_20y_check.json",
            root / "india_nsetools_symbol_coverage.csv",
        ),
    }
    for name, (json_path, csv_path) in items.items():
        providers[name] = {
            "summary_path": _rel(json_path, root),
            "summary_exists": json_path.exists(),
            "summary": _safe_read_json(json_path) if json_path.exists() else {},
            "csv": _csv_row_count(csv_path),
        }
    return providers


def discover_fundamental_data_files(root: Path) -> dict[str, Any]:
    bases = [
        root / "data",
        root / ".cache" / "fmp",
        root / ".cache" / "market_data",
        root / ".cache" / "py-yfinance",
    ]
    patterns = ("fundamental", "income", "balance", "cashflow", "cash_flow", "statement", "financial")
    files = []
    for base in bases:
        if not base.exists():
            continue
        for item in base.rglob("*"):
            if not item.is_file():
                continue
            if item.suffix.lower() not in {".csv", ".json", ".parquet", ".pkl"}:
                continue
            lowered = item.name.lower()
            if any(pattern in lowered for pattern in patterns):
                files.append(item)
    return {
        "candidate_file_count": int(len(files)),
        "candidate_files": [_rel(item, root) for item in sorted(files)[:50]],
        "note": "Candidates are filename-based; this only proves local files exist, not point-in-time fundamental quality.",
    }


def _best_lambdamart_panel(panels: list[dict[str, Any]]) -> dict[str, Any] | None:
    available = [panel for panel in panels if panel.get("available")]
    if not available:
        return None
    return max(
        available,
        key=lambda panel: (
            int(panel.get("query_size_summary", {}).get("query_count") or 0),
            int(panel.get("unique_tickers") or 0),
            int(panel.get("shape", {}).get("rows") or 0),
        ),
    )


def _build_overall_readiness(report: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    panels = report.get("lambdamart_panels", [])
    best_panel = _best_lambdamart_panel(panels)
    raw_bhavcopy = report.get("raw_nse", {}).get("raw_bhavcopy", {})
    raw_sec = report.get("raw_nse", {}).get("raw_sec_bhavdata", {})
    stores = report.get("bhavcopy_stores", {}).get("stores", {})
    price_store = stores.get("price", {})
    membership_store = stores.get("membership", {})
    benchmark_store = stores.get("benchmark", {})
    provider_reports = report.get("provider_reports", {})

    failures = []
    strengths = []
    stage = "no_india_dataset_artifacts_detected"
    structural_smoke_ready = False

    if best_panel:
        panel_ready = best_panel.get("readiness", {})
        structural_smoke_ready = bool(panel_ready.get("structural_smoke_ready"))
        if structural_smoke_ready:
            strengths.append(
                f"Existing LambdaMART panel is structurally trainable: {best_panel['path']}"
            )
        failures.extend(panel_ready.get("failures", []))
        stage = "format_valid_baseline_exists"
    else:
        failures.append("no usable India LambdaMART parquet panel was found")

    if raw_bhavcopy.get("file_count", 0) > 0 or raw_sec.get("file_count", 0) > 0:
        strengths.append("Local raw NSE bhavcopy/sec_bhavdata cache exists")
        if stage == "format_valid_baseline_exists":
            stage = "baseline_plus_raw_price_cache"
        else:
            stage = "raw_price_cache_collected"

    price_ready = (
        price_store.get("exists")
        and not price_store.get("missing_required_columns")
        and not price_store.get("read_error")
        and int(price_store.get("rows") or 0) > 0
    )
    membership_ready = (
        membership_store.get("exists")
        and not membership_store.get("missing_required_columns")
        and not membership_store.get("read_error")
        and int(membership_store.get("rows") or 0) > 0
    )
    benchmark_ready = (
        benchmark_store.get("exists")
        and not benchmark_store.get("missing_required_columns")
        and not benchmark_store.get("read_error")
        and int(benchmark_store.get("rows") or 0) > 0
    )

    if price_ready:
        strengths.append("Normalized bhavcopy price store exists")
    else:
        failures.append("normalized bhavcopy price store is missing or empty")
    if not membership_ready:
        failures.append("point-in-time/current membership store is missing or empty")
    if not benchmark_ready:
        failures.append("benchmark level store is missing or empty")

    bhavcopy_panel = next(
        (panel for panel in panels if "IN_LambdaMart_v2_bhavcopy" in panel.get("path", "")),
        None,
    )
    if not bhavcopy_panel or not bhavcopy_panel.get("available"):
        failures.append("IN_LambdaMart_v2_bhavcopy has not been built into LambdaMART parquet files")

    fmp_summary = provider_reports.get("fmp", {}).get("summary", {})
    if fmp_summary and int(fmp_summary.get("fmp_has_prices_and_fundamentals") or 0) == 0:
        failures.append("FMP coverage report shows 0 Indian stocks with prices and fundamentals")

    nsetools_summary = provider_reports.get("nsetools", {}).get("summary", {})
    if nsetools_summary and not nsetools_summary.get("history_api_available", False):
        failures.append("nsetools report confirms no usable historical OHLC API")

    fundamental_candidates = report.get("fundamental_data_candidates", {})
    if int(fundamental_candidates.get("candidate_file_count") or 0) == 0:
        failures.append("no local India fundamental snapshot/history files were discovered")

    final_training_ready = bool(best_panel and best_panel.get("readiness", {}).get("final_training_ready"))
    final_training_ready = final_training_ready and price_ready and membership_ready and benchmark_ready
    final_training_ready = final_training_ready and bool(bhavcopy_panel and bhavcopy_panel.get("available"))
    final_training_ready = final_training_ready and int(fundamental_candidates.get("candidate_file_count") or 0) > 0

    if final_training_ready:
        verdict = "ready_for_final_india_lambdamart_training"
    elif structural_smoke_ready:
        verdict = "not_ready_final_training_but_baseline_smoke_ready"
    else:
        verdict = "not_ready"

    return {
        "verdict": verdict,
        "stage": stage,
        "structural_smoke_ready": structural_smoke_ready,
        "final_training_ready": final_training_ready,
        "best_panel_path": best_panel.get("path") if best_panel else None,
        "strengths": strengths,
        "blocking_gaps": list(dict.fromkeys(failures)),
    }


def build_report(args: argparse.Namespace) -> dict[str, Any]:
    root = Path(args.root).expanduser().resolve()
    panels = sorted(path for path in root.glob("IN_LambdaMart*") if path.is_dir())
    if args.panel_dir:
        for item in args.panel_dir:
            candidate = (root / item).resolve() if not Path(item).is_absolute() else Path(item)
            if candidate not in panels:
                panels.append(candidate)

    report: dict[str, Any] = {
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "root": str(root),
        "as_of_date": args.as_of_date.isoformat(),
        "thresholds": {
            "min_tickers": args.min_tickers,
            "min_query_dates": args.min_query_dates,
            "min_rebalance_years": args.min_rebalance_years,
            "min_features": args.min_features,
            "max_unknown_sector_pct": args.max_unknown_sector_pct,
            "max_label_null_pct": args.max_label_null_pct,
            "min_walk_forward_folds": args.min_walk_forward_folds,
        },
        "plan_reference": {
            "path": _rel(root / "Fundamental_Agent_And_India_Dataset_Peer_Review.md", root),
            "summary": (
                "The prior plan requires about 500 Indian stocks, roughly 20 years of historical "
                "prices, sector/index metadata, forward excess-return labels, model-compatible "
                "features, validation gates, and enough walk-forward folds for stability."
            ),
        },
        "lambdamart_panels": [analyze_lambdamart_dir(path, root, args) for path in sorted(panels)],
        "raw_nse": {
            "raw_bhavcopy": analyze_raw_file_collection(root / "data" / "raw" / "nse" / "raw_bhavcopy", root, "raw_bhavcopy", args),
            "raw_sec_bhavdata": analyze_raw_file_collection(root / "data" / "raw" / "nse" / "raw_sec_bhavdata", root, "raw_sec_bhavdata", args),
            "benchmark_levels_csv": _table_basic_summary(root / "data" / "raw" / "nse" / "benchmark_levels.csv", root, ("date", "benchmark", "level")),
        },
        "bhavcopy_stores": analyze_bhavcopy_stores(root / args.bhavcopy_store_dir, root),
        "provider_reports": analyze_provider_reports(root),
        "fundamental_data_candidates": discover_fundamental_data_files(root),
    }
    report["overall_readiness"] = _build_overall_readiness(report, args)
    return report


def print_summary(report: dict[str, Any]) -> None:
    readiness = report["overall_readiness"]
    print("India dataset readiness")
    print(f"Verdict: {readiness['verdict']}")
    print(f"Stage: {readiness['stage']}")
    print(f"Best panel: {readiness.get('best_panel_path') or 'none'}")

    best_panel = _best_lambdamart_panel(report.get("lambdamart_panels", []))
    if best_panel:
        date_summary = best_panel.get("date_summary", {})
        query_summary = best_panel.get("query_size_summary", {})
        print(
            "Panel: "
            f"{best_panel.get('shape', {}).get('rows', 0)} rows, "
            f"{best_panel.get('unique_tickers', 0)} tickers, "
            f"{query_summary.get('query_count', 0)} query dates, "
            f"{date_summary.get('first_date')} -> {date_summary.get('last_date')}"
        )
        wf = best_panel.get("walk_forward_artifacts", {})
        print(f"Walk-forward folds: {wf.get('fold_count') or 0}")

    raw_bhavcopy = report.get("raw_nse", {}).get("raw_bhavcopy", {})
    raw_sec = report.get("raw_nse", {}).get("raw_sec_bhavdata", {})
    if raw_bhavcopy.get("exists"):
        dates = raw_bhavcopy.get("date_summary", {})
        print(
            "Raw bhavcopy: "
            f"{raw_bhavcopy.get('file_count', 0)} files, "
            f"{dates.get('first_date')} -> {dates.get('last_date')}"
        )
    if raw_sec.get("exists"):
        dates = raw_sec.get("date_summary", {})
        print(
            "Raw sec_bhavdata: "
            f"{raw_sec.get('file_count', 0)} files, "
            f"{dates.get('first_date')} -> {dates.get('last_date')}"
        )
    raw_bhavcopy_schema = raw_bhavcopy.get("schema_sample", {})
    raw_sec_schema = raw_sec.get("schema_sample", {})
    raw_parse_errors = int(raw_bhavcopy_schema.get("parse_error_count") or 0) + int(raw_sec_schema.get("parse_error_count") or 0)
    raw_schema_warnings = int(raw_bhavcopy_schema.get("missing_requirement_count") or 0) + int(raw_sec_schema.get("missing_requirement_count") or 0)
    if raw_parse_errors or raw_schema_warnings:
        print(
            "Raw parse/schema warnings: "
            f"{raw_parse_errors} parse error(s), {raw_schema_warnings} missing-schema sample(s)"
        )

    stores = report.get("bhavcopy_stores", {}).get("stores", {})
    price_store = stores.get("price", {})
    print(
        "Normalized bhavcopy price store: "
        f"{'present' if price_store.get('exists') and price_store.get('rows', 0) else 'missing/empty'}"
    )

    print("\nBlocking gaps")
    for gap in readiness.get("blocking_gaps", [])[:20]:
        print(f"- {gap}")
    if len(readiness.get("blocking_gaps", [])) > 20:
        print(f"- ... plus {len(readiness['blocking_gaps']) - 20} more")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Check locally collected Indian stock data and LambdaMART readiness."
    )
    parser.add_argument("--root", default=str(WORKTREE_ROOT), help="Workspace root to inspect.")
    parser.add_argument(
        "--output-json",
        default=str(REPORT_ARTIFACTS_ROOT / "india_dataset_readiness" / "india_dataset_readiness_report.json"),
        help="Where to write the machine-readable readiness report.",
    )
    parser.add_argument(
        "--panel-dir",
        action="append",
        default=[],
        help="Additional India LambdaMART panel directory to inspect.",
    )
    parser.add_argument(
        "--bhavcopy-store-dir",
        default=str(INDIA_DATASETS_ROOT / "bhavcopy_stores"),
        help="Normalized bhavcopy store directory created by prepare_india_bhavcopy_stores.py.",
    )
    parser.add_argument(
        "--raw-sample-per-year",
        type=int,
        default=3,
        help="CSV/ZIP files to schema-sample per year for each raw NSE directory. Use 0 to sample all.",
    )
    parser.add_argument(
        "--raw-sample-rows",
        type=int,
        default=100,
        help="Rows to read from each sampled raw CSV/ZIP file.",
    )
    parser.add_argument("--min-tickers", type=int, default=400)
    parser.add_argument("--min-query-dates", type=int, default=30)
    parser.add_argument("--min-rebalance-years", type=float, default=15.0)
    parser.add_argument("--min-features", type=int, default=20)
    parser.add_argument("--max-unknown-sector-pct", type=float, default=20.0)
    parser.add_argument("--max-label-null-pct", type=float, default=5.0)
    parser.add_argument("--min-walk-forward-folds", type=int, default=5)
    parser.add_argument(
        "--as-of-date",
        type=lambda value: datetime.strptime(value, "%Y-%m-%d").date(),
        default=date.today(),
        help="Date used for future-file checks, in YYYY-MM-DD format.",
    )
    parser.add_argument(
        "--fail-on-not-ready",
        action="store_true",
        help="Exit non-zero when the final India dataset is not ready.",
    )
    return parser


def main() -> int:
    args = build_arg_parser().parse_args()
    report = build_report(args)
    print_summary(report)

    output_path = Path(args.output_json)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, default=_json_default) + "\n", encoding="utf-8")
    print(f"\nWrote report: {output_path}")

    if args.fail_on_not_ready and not report["overall_readiness"]["final_training_ready"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
