"""Prepare local file-backed stores for the India bhavcopy LambdaMART build.

This utility does not need vendor APIs. It either:
  - writes schema templates so the required stores are explicit, or
  - normalizes locally downloaded NSE bhavcopy CSV/ZIP files into the price
    parquet consumed by datasetBuilder's --price-provider bhavcopy path.

PIT membership and benchmark levels are intentionally explicit inputs because
they are different data products from daily equity bhavcopy files.
"""

from __future__ import annotations

import argparse
import json
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Iterable

import pandas as pd

from investment_research.platform.paths import INDIA_DATASETS_ROOT


PRICE_COLUMNS = [
    "date",
    "symbol",
    "isin",
    "open",
    "high",
    "low",
    "close",
    "previous_close",
    "adj_close",
    "volume",
    "turnover",
    "delivery_qty",
    "delivery_pct",
]

MEMBERSHIP_COLUMNS = [
    "ticker",
    "isin",
    "nse_symbol",
    "bse_code",
    "company_name",
    "sector",
    "industry",
    "source_sector",
    "index_name",
    "effective_from",
    "effective_to",
]

BENCHMARK_COLUMNS = [
    "date",
    "benchmark",
    "level",
]

CORPORATE_ACTION_COLUMNS = [
    "date",
    "ticker",
    "isin",
    "adjustment_factor",
    "event_type",
    "description",
]


def _write_template(path: Path, columns: list[str]) -> None:
    if path.exists():
        return
    pd.DataFrame(columns=columns).to_csv(path, index=False)


def _column_lookup(frame: pd.DataFrame) -> dict[str, str]:
    return {str(column).strip().upper(): column for column in frame.columns}


def _first_available_column(lookup: dict[str, str], candidates: Iterable[str]) -> str | None:
    for candidate in candidates:
        column = lookup.get(candidate.upper())
        if column:
            return column
    return None


def _normalize_bhavcopy_frame(frame: pd.DataFrame, source_name: str) -> pd.DataFrame:
    lookup = _column_lookup(frame)
    symbol_col = _first_available_column(lookup, ("SYMBOL", "TCKRSYMB"))
    open_col = _first_available_column(lookup, ("OPEN", "OPEN_PRICE", "OPNPRIC"))
    high_col = _first_available_column(lookup, ("HIGH", "HIGH_PRICE", "HGHPRIC"))
    low_col = _first_available_column(lookup, ("LOW", "LOW_PRICE", "LWPRIC"))
    close_col = _first_available_column(lookup, ("CLOSE", "CLOSE_PRICE", "LAST_PRICE", "CLSPRIC"))
    required = {
        "SYMBOL": symbol_col,
        "OPEN/OPEN_PRICE": open_col,
        "HIGH/HIGH_PRICE": high_col,
        "LOW/LOW_PRICE": low_col,
        "CLOSE/CLOSE_PRICE": close_col,
    }
    missing = [name for name, column in required.items() if column is None]
    if missing:
        raise ValueError(f"{source_name} missing bhavcopy columns: {missing}")

    series_col = _first_available_column(lookup, ("SERIES", "SCTYSRS"))
    if series_col:
        frame = frame.loc[frame[series_col].astype(str).str.strip().str.upper().eq("EQ")].copy()

    normalized = pd.DataFrame(index=frame.index)
    date_col = _first_available_column(lookup, ("TIMESTAMP", "DATE", "TRADE_DATE", "DATE1", "TRADDT"))
    if date_col:
        timestamp = frame[date_col]
        if timestamp.astype(str).str.match(r"^\d{2}-[A-Za-z]{3}-\d{4}$").all():
            normalized["date"] = pd.to_datetime(timestamp, format="%d-%b-%Y", errors="coerce")
        else:
            normalized["date"] = pd.to_datetime(timestamp, errors="coerce")
    else:
        normalized["date"] = pd.NaT
    normalized["symbol"] = frame[symbol_col].astype(str).str.strip().str.upper()

    isin_col = lookup.get("ISIN") or lookup.get("ISIN CODE") or lookup.get("ISIN_CODE")
    normalized["isin"] = frame[isin_col].astype(str).str.strip() if isin_col else ""
    normalized["open"] = pd.to_numeric(frame[open_col], errors="coerce")
    normalized["high"] = pd.to_numeric(frame[high_col], errors="coerce")
    normalized["low"] = pd.to_numeric(frame[low_col], errors="coerce")
    normalized["close"] = pd.to_numeric(frame[close_col], errors="coerce")
    previous_close_col = _first_available_column(lookup, ("PREVCLOSE", "PREV_CLOSE", "PRVSCLSGPRIC"))
    normalized["previous_close"] = (
        pd.to_numeric(frame[previous_close_col], errors="coerce") if previous_close_col else float("nan")
    )

    adj_col = lookup.get("ADJ_CLOSE") or lookup.get("ADJUSTED_CLOSE")
    normalized["adj_close"] = pd.to_numeric(frame[adj_col], errors="coerce") if adj_col else float("nan")
    volume_col = _first_available_column(
        lookup,
        ("TOTTRDQTY", "TTL_TRD_QNTY", "VOLUME", "TRADED_QUANTITY", "TTLTRADGVOL"),
    )
    normalized["volume"] = pd.to_numeric(frame[volume_col], errors="coerce") if volume_col else float("nan")
    turnover_col = _first_available_column(lookup, ("TOTTRDVAL", "TURNOVER_LACS", "TTLTRFVAL"))
    normalized["turnover"] = pd.to_numeric(frame[turnover_col], errors="coerce") if turnover_col else float("nan")
    if turnover_col and str(turnover_col).strip().upper() == "TURNOVER_LACS":
        normalized["turnover"] = normalized["turnover"] * 100_000
    delivery_qty_col = _first_available_column(lookup, ("DELIV_QTY", "DELIVERY_QTY", "DELIVERABLE_QTY"))
    normalized["delivery_qty"] = pd.to_numeric(frame[delivery_qty_col], errors="coerce") if delivery_qty_col else float("nan")
    delivery_pct_col = _first_available_column(lookup, ("DELIV_PER", "DELIVERY_PCT", "DELIVERABLE_PCT"))
    normalized["delivery_pct"] = pd.to_numeric(frame[delivery_pct_col], errors="coerce") if delivery_pct_col else float("nan")
    normalized["source_file"] = source_name
    normalized = normalized.dropna(subset=["date", "symbol", "close"])
    return normalized[PRICE_COLUMNS + ["source_file"]]


def _read_bhavcopy_file(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as archive:
            csv_name = next((name for name in archive.namelist() if name.lower().endswith(".csv")), "")
            if not csv_name:
                raise ValueError(f"{path} contains no CSV file")
            with archive.open(csv_name) as handle:
                frame = pd.read_csv(handle)
        return _normalize_bhavcopy_frame(frame, path.name)
    frame = pd.read_csv(path)
    return _normalize_bhavcopy_frame(frame, path.name)


def build_price_store(raw_bhavcopy_dir: Path | list[Path], output_path: Path) -> dict:
    raw_dirs = raw_bhavcopy_dir if isinstance(raw_bhavcopy_dir, list) else [raw_bhavcopy_dir]
    files = sorted(
        path
        for raw_dir in raw_dirs
        for path in raw_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in {".csv", ".zip"}
    )
    if not files:
        raise FileNotFoundError(f"No CSV/ZIP bhavcopy files found under {raw_dirs}")

    chunks = []
    errors = {}
    for path in files:
        try:
            chunks.append(_read_bhavcopy_file(path))
        except Exception as exc:
            errors[str(path)] = str(exc)

    if not chunks:
        raise ValueError(f"No bhavcopy files could be parsed. Errors: {errors}")
    frame = pd.concat(chunks, ignore_index=True)
    frame = _combine_duplicate_price_rows(frame)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(output_path, index=False)
    return {
        "path": str(output_path),
        "rows": int(len(frame)),
        "symbols": int(frame["symbol"].nunique()),
        "first_date": frame["date"].min().date().isoformat() if not frame.empty else None,
        "last_date": frame["date"].max().date().isoformat() if not frame.empty else None,
        "files_seen": int(len(files)),
        "files_parsed": int(len(chunks)),
        "raw_dirs": [str(path) for path in raw_dirs],
        "parse_errors": errors,
    }


def _last_non_null(values: pd.Series):
    usable = values.dropna()
    if usable.empty:
        return pd.NA
    return usable.iloc[-1]


def _combine_duplicate_price_rows(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame
    working = frame.copy()
    working["_non_null_count"] = working[PRICE_COLUMNS].notna().sum(axis=1)
    working = working.sort_values(["symbol", "date", "_non_null_count", "source_file"])
    rows = []
    for (_, _), group in working.groupby(["date", "symbol"], sort=False):
        row = {column: _last_non_null(group[column]) for column in PRICE_COLUMNS}
        row["source_file"] = ";".join(sorted({str(value) for value in group["source_file"].dropna()}))
        rows.append(row)
    combined = pd.DataFrame(rows)
    return combined.sort_values(["symbol", "date"]).reset_index(drop=True)


def _copy_or_template(source: str | None, destination: Path, columns: list[str]) -> dict:
    if source:
        source_path = Path(source).expanduser().resolve()
        if not source_path.exists():
            raise FileNotFoundError(f"Input file not found: {source_path}")
        suffix = source_path.suffix.lower()
        frame = pd.read_parquet(source_path) if suffix == ".parquet" else pd.read_csv(source_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(destination, index=False)
        return {"path": str(destination), "rows": int(len(frame)), "source": str(source_path)}
    template_path = destination.with_suffix(".template.csv")
    _write_template(template_path, columns)
    return {"template": str(template_path), "note": "Fill this template, then rerun with the matching input flag."}


def run(args: argparse.Namespace) -> dict:
    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "created_at": datetime.now().isoformat(),
        "output_dir": str(output_dir),
        "stores": {},
    }

    price_output = output_dir / "bhavcopy_prices.parquet"
    raw_price_dirs = []
    if args.raw_bhavcopy_dir:
        raw_price_dirs.append(Path(args.raw_bhavcopy_dir).expanduser().resolve())
    if getattr(args, "raw_sec_bhavdata_dir", None):
        raw_price_dirs.append(Path(args.raw_sec_bhavdata_dir).expanduser().resolve())

    if raw_price_dirs:
        manifest["stores"]["price"] = build_price_store(
            raw_price_dirs,
            price_output,
        )
    else:
        _write_template(output_dir / "bhavcopy_prices.template.csv", PRICE_COLUMNS)
        manifest["stores"]["price"] = {
            "template": str(output_dir / "bhavcopy_prices.template.csv"),
            "note": "Provide --raw-bhavcopy-dir with downloaded NSE bhavcopy CSV/ZIP files to build bhavcopy_prices.parquet.",
        }

    manifest["stores"]["membership"] = _copy_or_template(
        args.membership_input,
        output_dir / "pit_membership.parquet",
        MEMBERSHIP_COLUMNS,
    )
    manifest["stores"]["benchmark"] = _copy_or_template(
        args.benchmark_input,
        output_dir / "benchmark_levels.parquet",
        BENCHMARK_COLUMNS,
    )
    if args.corporate_actions_input:
        manifest["stores"]["corporate_actions"] = _copy_or_template(
            args.corporate_actions_input,
            output_dir / "corporate_action_factors.parquet",
            CORPORATE_ACTION_COLUMNS,
        )
    else:
        _write_template(output_dir / "corporate_action_factors.template.csv", CORPORATE_ACTION_COLUMNS)
        manifest["stores"]["corporate_actions"] = {
            "template": str(output_dir / "corporate_action_factors.template.csv"),
            "note": "Optional. Omit --corporate-actions in datasetBuilder until this exists.",
        }

    manifest["dataset_builder_command"] = (
        "venv/bin/python -m investment_research.data.fundamental.datasetBuilder "
        "--market IN --price-provider bhavcopy "
        f"--bhavcopy-price-store {output_dir / 'bhavcopy_prices.parquet'} "
        f"--india-membership-history {output_dir / 'pit_membership.parquet'} "
        f"--benchmark-store {output_dir / 'benchmark_levels.parquet'} "
        "--benchmark nifty500 --rebalance month_end "
        "--output-dir IN_LambdaMart_v2_bhavcopy"
    )

    manifest_path = output_dir / "store_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return manifest


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare local India bhavcopy store files for datasetBuilder.")
    parser.add_argument("--output-dir", default=str(INDIA_DATASETS_ROOT / "bhavcopy_stores"), help="Output directory for normalized stores/templates")
    parser.add_argument("--raw-bhavcopy-dir", default=None, help="Directory containing downloaded NSE bhavcopy CSV/ZIP files")
    parser.add_argument("--raw-sec-bhavdata-dir", default=None, help="Directory containing downloaded NSE sec_bhavdata_full CSV files")
    parser.add_argument("--membership-input", default=None, help="Existing PIT membership CSV/parquet to convert to pit_membership.parquet")
    parser.add_argument("--benchmark-input", default=None, help="Existing benchmark level CSV/parquet to convert to benchmark_levels.parquet")
    parser.add_argument("--corporate-actions-input", default=None, help="Optional corporate-action factor CSV/parquet")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    manifest = run(args)
    print(json.dumps(manifest, indent=2, default=str))


if __name__ == "__main__":
    main()
