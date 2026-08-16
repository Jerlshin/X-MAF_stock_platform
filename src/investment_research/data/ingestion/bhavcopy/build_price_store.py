"""Phase 1 India price/benchmark store builder (staged + resumable).

Runs in short, resumable stages because the execution sandbox caps each call at
~45s and kills background processes at the call boundary. No vendor APIs.

Stages (CLI):
  parse     -> normalize raw NSE files into shard parquet (time-budgeted,
               resumable via a manifest; re-invoke until 'parse complete')
  finalize  -> concat shards, dedup (date,symbol), back-fill ISIN, apply
               corporate-action adjustment, write bhavcopy_prices.parquet
  benchmark -> build benchmark_levels.parquet from raw_index_close + CSV
  status    -> print progress

Outputs under data/datasets/india/bhavcopy_stores/:
  _shards/shard_*.parquet            (intermediate, removable after finalize)
  bhavcopy_prices.parquet
  benchmark_levels.parquet
  phase1_build_summary.json

Corporate-action method (self-contained): on a normal day PREVCLOSE == previous
CLOSE; on a split/bonus/rights ex-date the exchange reports an adjusted
PREVCLOSE, so r = PREVCLOSE(t)/CLOSE(t-1) drops to ~0.5/~0.2 etc. The
back-adjustment factor for day u is the product of every event ratio with
ex-date strictly after u, leaving recent prices in current terms.
"""

from __future__ import annotations

import argparse
import glob
import json
import time
import zipfile
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pandas as pd

from investment_research.platform.paths import INDIA_DATASETS_ROOT


RAW_NSE = INDIA_DATASETS_ROOT / "raw" / "nse"
RAW_BHAVCOPY = RAW_NSE / "raw_bhavcopy"
RAW_SEC = RAW_NSE / "raw_sec_bhavdata"
RAW_INDEX = RAW_NSE / "raw_index_close"
BENCHMARK_CSV = RAW_NSE / "benchmark_levels.csv"
OUT_DIR = INDIA_DATASETS_ROOT / "bhavcopy_stores"
SHARD_DIR = OUT_DIR / "_shards"
MANIFEST = OUT_DIR / "_parse_manifest.json"

# Corporate-action detection on the same-day close/prev_close ratio. NSE old
# bhavcopy reports an UNADJUSTED prev_close (== literal prior close), so a
# split/bonus shows up as the ex-date ratio close/prev_close (e.g. 0.5 for 1:1).
# NSE circuit bands cap legitimate single-day moves at +-20%, so any move beyond
# that band is a corporate action, not trading.
EVENT_DROP, EVENT_RISE = 0.80, 1.25   # ratio outside [0.80, 1.25] => event
SANITY_LO, SANITY_HI = 0.02, 50.0
SHARD_EVERY = 800        # files per shard
DEFAULT_BUDGET = 35.0    # seconds per parse call

NIFTY500_ALIASES = {"S&P CNX 500", "CNX 500", "NIFTY 500", "NIFTY500"}
NIFTY50_ALIASES = {"S&P CNX NIFTY", "CNX NIFTY", "NIFTY 50", "NIFTY50", "NIFTY"}

PRICE_OUT_COLS = [
    "date", "symbol", "isin", "open", "high", "low", "close",
    "adj_open", "adj_high", "adj_low", "adj_close", "adj_factor",
    "prev_close", "volume", "turnover", "delivery_qty", "delivery_pct", "source",
]
SHARD_COLS = [
    "date", "symbol", "isin", "open", "high", "low", "close",
    "prev_close", "volume", "turnover", "delivery_qty", "delivery_pct", "source",
]

# Field-level source precedence (higher wins), per the ingestion plan section 7.4.
# The official exchange bhavcopy is authoritative for traded prices; the derived
# securities bhavdata product is the only source that carries delivery figures.
# Ranking per field group rather than per row keeps official OHLC *and* delivery
# instead of forcing a choice between them.
OHLC_SOURCE_RANK = {
    "nse_udiff_bhavcopy": 100,
    "nse_legacy_bhavcopy": 90,
    "sec_bhavdata": 60,
    "yfinance": 30,
}
DELIVERY_SOURCE_RANK = {
    "sec_bhavdata": 100,
    "nse_udiff_bhavcopy": 40,
    "nse_legacy_bhavcopy": 40,
    "yfinance": 10,
}
_UNKNOWN_SOURCE_RANK = 1

OHLC_FIELDS = ("open", "high", "low", "close", "prev_close", "isin")
VOLUME_FIELDS = ("volume", "turnover")
DELIVERY_FIELDS = ("delivery_qty", "delivery_pct")


def _rank_series(sources: pd.Series, table: dict[str, int]) -> pd.Series:
    return sources.map(table).fillna(_UNKNOWN_SOURCE_RANK).astype("int16")


def _merge_field_group(
    frame: pd.DataFrame,
    fields: tuple[str, ...],
    rank_column: str,
    *,
    require: str | None = None,
) -> pd.DataFrame:
    """Pick each field group from its highest-ranked source that actually has data.

    ``require`` names the column that must be non-null for a candidate row to be
    considered. Without it a source that reports the group as all-NaN would win on
    rank alone and blank a populated lower-ranked value, which section 7.4 forbids.
    """

    # Subset the columns *before* sorting. Sorting the full frame materializes a
    # copy of every column, which on a ten-year national market history is
    # several gigabytes and the difference between running and being OOM-killed.
    columns = ["symbol", "date", rank_column, *fields]
    if require is not None and require not in columns:
        columns.append(require)
    candidates = frame[columns]
    if require is not None:
        candidates = candidates.loc[candidates[require].notna()]
    if candidates.empty:
        return frame.loc[[], ["symbol", "date", *fields]]
    picked = candidates.sort_values(
        ["symbol", "date", rank_column], ascending=[True, True, False], kind="stable"
    ).drop_duplicates(["symbol", "date"], keep="first")
    del candidates
    return picked[["symbol", "date", *fields]]


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _f32(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").astype("float32")


def _first_column(df: pd.DataFrame, *names: str) -> str | None:
    return next((name for name in names if name in df.columns), None)


def _read_old_zip(path: Path) -> pd.DataFrame | None:
    with zipfile.ZipFile(path) as z:
        name = next((n for n in z.namelist() if n.lower().endswith(".csv")), None)
        if not name:
            return None
        df = pd.read_csv(z.open(name))
    df.columns = [str(c).strip().upper() for c in df.columns]
    series_col = _first_column(df, "SERIES", "SCTYSRS")
    symbol_col = _first_column(df, "SYMBOL", "TCKRSYMB")
    if series_col is None or symbol_col is None:
        return None
    df = df[df[series_col].astype(str).str.strip().str.upper() == "EQ"]
    if df.empty:
        return None
    date_col = _first_column(df, "TIMESTAMP", "DATE1", "TRADDT")
    open_col = _first_column(df, "OPEN", "OPEN_PRICE", "OPNPRIC")
    high_col = _first_column(df, "HIGH", "HIGH_PRICE", "HGHPRIC")
    low_col = _first_column(df, "LOW", "LOW_PRICE", "LWPRIC")
    close_col = _first_column(df, "CLOSE", "CLOSE_PRICE", "CLSPRIC")
    previous_close_col = _first_column(df, "PREVCLOSE", "PREV_CLOSE", "PRVSCLSGPRIC")
    if None in {date_col, open_col, high_col, low_col, close_col, previous_close_col}:
        return None
    out = pd.DataFrame()
    out["date"] = pd.to_datetime(df[date_col], errors="coerce")
    out["symbol"] = df[symbol_col].astype(str).str.strip().str.upper()
    out["isin"] = df["ISIN"].astype(str).str.strip() if "ISIN" in df.columns else ""
    out["open"] = _f32(df[open_col])
    out["high"] = _f32(df[high_col])
    out["low"] = _f32(df[low_col])
    out["close"] = _f32(df[close_col])
    out["prev_close"] = _f32(df[previous_close_col])
    volume_col = _first_column(df, "TOTTRDQTY", "TTL_TRD_QNTY", "TTLTRADGVOL")
    turnover_col = _first_column(df, "TOTTRDVAL", "TTLTRFVAL")
    out["volume"] = _f32(df[volume_col]) if volume_col else np.float32("nan")
    out["turnover"] = _f32(df[turnover_col]) if turnover_col else np.float32("nan")
    out["delivery_qty"] = np.float32("nan")
    out["delivery_pct"] = np.float32("nan")
    out["source"] = "nse_udiff_bhavcopy" if "TRADDT" in df.columns else "nse_legacy_bhavcopy"
    return out.dropna(subset=["date", "symbol", "close"])


_XLSX_NAMESPACE = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def _xlsx_column_index(reference: str) -> int:
    result = 0
    for character in str(reference):
        if not character.isalpha():
            break
        result = result * 26 + (ord(character.upper()) - ord("A") + 1)
    if result < 1:
        raise ValueError(f"invalid XLSX cell reference: {reference!r}")
    return result - 1


def _read_xlsx_table(path: Path) -> pd.DataFrame:
    """Read the simple worksheet format NSE occasionally serves as ``.csv``.

    This deliberately uses the standard library instead of making the entire
    ingestion pipeline depend on openpyxl for a rare exchange-format anomaly.
    """

    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        sheet_name = next(
            (name for name in sorted(names) if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")),
            None,
        )
        if sheet_name is None:
            raise ValueError("XLSX payload contains no worksheet")

        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            shared_root = ElementTree.fromstring(archive.read("xl/sharedStrings.xml"))
            shared_strings = [
                "".join(node.text or "" for node in item.findall(".//m:t", _XLSX_NAMESPACE))
                for item in shared_root.findall("m:si", _XLSX_NAMESPACE)
            ]

        sheet_root = ElementTree.fromstring(archive.read(sheet_name))
        rows: list[list[object]] = []
        for row in sheet_root.findall(".//m:sheetData/m:row", _XLSX_NAMESPACE):
            values: dict[int, object] = {}
            for cell in row.findall("m:c", _XLSX_NAMESPACE):
                column_index = _xlsx_column_index(cell.get("r", ""))
                cell_type = cell.get("t", "")
                value_node = cell.find("m:v", _XLSX_NAMESPACE)
                raw_value = value_node.text if value_node is not None else ""
                if cell_type == "s" and raw_value:
                    value: object = shared_strings[int(raw_value)]
                elif cell_type == "inlineStr":
                    value = "".join(
                        node.text or "" for node in cell.findall(".//m:t", _XLSX_NAMESPACE)
                    )
                else:
                    value = raw_value or ""
                values[column_index] = value
            if values:
                width = max(values) + 1
                rows.append([values.get(index, "") for index in range(width)])

    if not rows:
        raise ValueError("XLSX worksheet contains no rows")
    width = max(len(row) for row in rows)
    padded = [row + [""] * (width - len(row)) for row in rows]
    headers = [str(value).strip() for value in padded[0]]
    if not any(headers):
        raise ValueError("XLSX worksheet header is empty")
    return pd.DataFrame(padded[1:], columns=headers)


def _read_sec_csv(path: Path) -> pd.DataFrame | None:
    if zipfile.is_zipfile(path):
        df = _read_xlsx_table(path)
    else:
        try:
            df = pd.read_csv(path, encoding="utf-8")
        except UnicodeDecodeError:
            df = pd.read_csv(path, encoding="latin-1")
    df.columns = [str(c).strip().upper() for c in df.columns]
    if "SERIES" not in df.columns or "SYMBOL" not in df.columns:
        return None
    df = df[df["SERIES"].astype(str).str.strip().str.upper() == "EQ"]
    if df.empty:
        return None
    out = pd.DataFrame()
    out["date"] = pd.to_datetime(df["DATE1"].astype(str).str.strip(), format="%d-%b-%Y", errors="coerce")
    out["symbol"] = df["SYMBOL"].astype(str).str.strip().str.upper()
    out["isin"] = ""
    out["open"] = _f32(df["OPEN_PRICE"])
    out["high"] = _f32(df["HIGH_PRICE"])
    out["low"] = _f32(df["LOW_PRICE"])
    out["close"] = _f32(df["CLOSE_PRICE"])
    out["prev_close"] = _f32(df["PREV_CLOSE"])
    out["volume"] = _f32(df["TTL_TRD_QNTY"]) if "TTL_TRD_QNTY" in df.columns else np.float32("nan")
    # normalize turnover to rupees (sec TURNOVER_LACS is in lakhs; old TOTTRDVAL is rupees)
    out["turnover"] = _f32(df["TURNOVER_LACS"]) * np.float32(1e5) if "TURNOVER_LACS" in df.columns else np.float32("nan")
    out["delivery_qty"] = _f32(df["DELIV_QTY"]) if "DELIV_QTY" in df.columns else np.float32("nan")
    out["delivery_pct"] = _f32(df["DELIV_PER"]) if "DELIV_PER" in df.columns else np.float32("nan")
    out["source"] = "sec_bhavdata"
    return out.dropna(subset=["date", "symbol", "close"])


def _load_manifest(manifest_path: Path = MANIFEST) -> dict:
    if manifest_path.exists():
        return json.loads(manifest_path.read_text())
    return {"done": [], "shard_idx": 0, "errors": {}}


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _save_manifest(m: dict, manifest_path: Path = MANIFEST) -> None:
    _atomic_write_text(manifest_path, json.dumps(m, sort_keys=True))


def parse_status(
    *,
    raw_bhavcopy: Path = RAW_BHAVCOPY,
    raw_sec: Path = RAW_SEC,
    shard_dir: Path = SHARD_DIR,
    manifest_path: Path = MANIFEST,
) -> dict:
    man = _load_manifest(manifest_path)
    jobs = [*sorted(raw_bhavcopy.glob("*.zip")), *sorted(raw_sec.glob("*.csv"))]
    done = set(man.get("done", []))
    return {
        "done": len(done),
        "total": len(jobs),
        "pending": sum(1 for path in jobs if path.name not in done),
        "shards": len(list(shard_dir.glob("shard_*.parquet"))),
        "errors": dict(man.get("errors", {})),
        "complete": bool(jobs) and all(path.name in done for path in jobs),
    }


def stage_parse(
    budget: float,
    *,
    raw_bhavcopy: Path = RAW_BHAVCOPY,
    raw_sec: Path = RAW_SEC,
    shard_dir: Path = SHARD_DIR,
    manifest_path: Path = MANIFEST,
) -> dict:
    shard_dir.mkdir(parents=True, exist_ok=True)
    man = _load_manifest(manifest_path)
    man.setdefault("errors", {})
    done = set(man["done"])
    jobs = [(str(p), "old") for p in sorted(raw_bhavcopy.glob("*.zip"))]
    jobs += [(str(p), "sec") for p in sorted(raw_sec.glob("*.csv"))]
    pending = [(p, k) for (p, k) in jobs if Path(p).name not in done]
    log(f"parse: {len(done)} done, {len(pending)} pending of {len(jobs)} total")
    if not pending:
        log("parse complete")
        return parse_status(
            raw_bhavcopy=raw_bhavcopy,
            raw_sec=raw_sec,
            shard_dir=shard_dir,
            manifest_path=manifest_path,
        )

    t0 = time.time()
    buf, newly = [], []
    flushed = 0
    for p, kind in pending:
        if time.time() - t0 > budget:
            break
        try:
            df = _read_old_zip(Path(p)) if kind == "old" else _read_sec_csv(Path(p))
            if df is not None and not df.empty:
                buf.append(df)
                newly.append(Path(p).name)
                man["errors"].pop(Path(p).name, None)
            else:
                man["errors"][Path(p).name] = "file contained no usable EQ price rows"
        except Exception as exc:  # noqa: BLE001
            log(f"  parse error {Path(p).name}: {exc}")
            man["errors"][Path(p).name] = f"{type(exc).__name__}: {exc}"
        if len(buf) >= SHARD_EVERY:
            flushed += _flush(buf, man, shard_dir=shard_dir); buf = []
            done.update(newly); man["done"] = sorted(done); _save_manifest(man, manifest_path); newly = []
    if buf:
        flushed += _flush(buf, man, shard_dir=shard_dir)
        done.update(newly); man["done"] = sorted(done); _save_manifest(man, manifest_path)
    elif man.get("errors"):
        _save_manifest(man, manifest_path)
    remaining = len(jobs) - len(done)
    log(f"parse: wrote {flushed} shard(s); {len(done)} done, {remaining} remaining")
    log("parse complete" if remaining == 0 else "parse incomplete - re-invoke")
    return parse_status(
        raw_bhavcopy=raw_bhavcopy,
        raw_sec=raw_sec,
        shard_dir=shard_dir,
        manifest_path=manifest_path,
    )


def _flush(buf: list[pd.DataFrame], man: dict, *, shard_dir: Path = SHARD_DIR) -> int:
    if not buf:
        return 0
    shard = pd.concat(buf, ignore_index=True)[SHARD_COLS]
    path = shard_dir / f"shard_{man['shard_idx']:04d}.parquet"
    temporary = path.with_suffix(path.suffix + ".tmp")
    shard.to_parquet(temporary, index=False)
    temporary.replace(path)
    man["shard_idx"] += 1
    log(f"  flushed {path.name}: {len(shard):,} rows")
    return 1


def stage_finalize(*, shard_dir: Path = SHARD_DIR, out_dir: Path = OUT_DIR) -> dict:
    shards = sorted(glob.glob(str(shard_dir / "shard_*.parquet")))
    if not shards:
        raise SystemExit("no shards found - run parse first")
    log(f"finalize: loading {len(shards)} shards")
    out_path = out_dir / "bhavcopy_prices.parquet"
    inputs = [pd.read_parquet(s, columns=SHARD_COLS) for s in shards]
    existing_rows = 0
    if out_path.exists():
        existing = pd.read_parquet(out_path, columns=SHARD_COLS)
        existing_rows = len(existing)
        # Fresh shards precede the durable base so a corrected re-download wins
        # when source priority is otherwise equal.
        inputs.append(existing)
    df = pd.concat(inputs, ignore_index=True)
    log(f"  combined rows: {len(df):,}")

    isin_src = df.loc[df["isin"].astype(str).str.match(r"^IN[A-Z0-9]{10}$", na=False), ["symbol", "isin", "date"]]
    isin_src = isin_src.sort_values("date").drop_duplicates("symbol", keep="last")
    isin_map = dict(zip(isin_src["symbol"], isin_src["isin"]))
    df["isin"] = df["symbol"].map(isin_map).fillna("")
    del isin_src

    # Field-level precedence, not row-level dedup. A single (symbol, date) may be
    # reported by the official bhavcopy and by sec_bhavdata; the official file wins
    # for traded prices while sec_bhavdata contributes the delivery columns it alone
    # publishes. Choosing one whole row would silently discard one or the other.
    # Categoricals keep the repeated symbol/source strings out of the sort keys.
    df["symbol"] = df["symbol"].astype("category")
    df["source"] = df["source"].astype("category")
    df["_ohlc_rank"] = _rank_series(df["source"].astype(str), OHLC_SOURCE_RANK)
    df["_delivery_rank"] = _rank_series(df["source"].astype(str), DELIVERY_SOURCE_RANK)

    ohlc = _merge_field_group(df, OHLC_FIELDS, "_ohlc_rank", require="close")
    volume = _merge_field_group(df, VOLUME_FIELDS, "_ohlc_rank", require="volume")
    delivery = _merge_field_group(df, DELIVERY_FIELDS, "_delivery_rank", require="delivery_qty")
    provenance = _merge_field_group(df, ("source",), "_ohlc_rank", require="close")
    del df

    df = (
        provenance.merge(ohlc, on=["symbol", "date"], how="left")
        .merge(volume, on=["symbol", "date"], how="left")
        .merge(delivery, on=["symbol", "date"], how="left")
    )
    del ohlc, volume, delivery, provenance
    df["symbol"] = df["symbol"].astype(str)
    df["source"] = df["source"].astype(str)
    for column in SHARD_COLS:
        if column not in df.columns:
            df[column] = np.float32("nan")
    df["isin"] = df["isin"].fillna("")
    df = df.dropna(subset=["close"]).reset_index(drop=True)
    delivery_rows = int(df["delivery_qty"].notna().sum())
    log(f"  rows after merge: {len(df):,} | symbols: {df['symbol'].nunique():,}")
    log(f"  OHLC provenance: {df['source'].value_counts().to_dict()}")
    log(f"  rows carrying delivery: {delivery_rows:,}")

    df = df.sort_values(["symbol", "date"]).reset_index(drop=True)
    # ex-date corporate-action ratio = close / prev_close (same row)
    r = (df["close"] / df["prev_close"]).astype("float64")
    is_event = ((r < EVENT_DROP) | (r > EVENT_RISE)) & (r > SANITY_LO) & (r < SANITY_HI) & r.notna()
    df["_er"] = np.where(is_event, r, 1.0)
    df["_R"] = df[::-1].groupby("symbol", sort=False)["_er"].cumprod()
    df["adj_factor"] = (df["_R"] / df["_er"]).astype("float32")
    for col in ("open", "high", "low", "close"):
        df[f"adj_{col}"] = (df[col] * df["adj_factor"]).astype("float32")
    n_events = int(is_event.sum())
    n_event_symbols = int(df.loc[is_event.values, "symbol"].nunique())
    df = df.drop(columns=["_er", "_R"])

    out_dir.mkdir(parents=True, exist_ok=True)
    out = df[PRICE_OUT_COLS].copy()
    out["symbol"] = out["symbol"].astype("category")
    out["source"] = out["source"].astype("category")
    temporary = out_path.with_suffix(out_path.suffix + ".tmp")
    out.to_parquet(temporary, index=False)
    temporary.replace(out_path)

    per_year = df.assign(y=df["date"].dt.year).groupby("y")["symbol"].nunique().to_dict()
    summary = {
        "path": str(out_path),
        "rows": int(len(out)),
        "symbols": int(df["symbol"].nunique()),
        "first_date": df["date"].min().date().isoformat(),
        "last_date": df["date"].max().date().isoformat(),
        "isin_coverage_pct": round(float((out["isin"].astype(str).str.len() > 0).mean()) * 100, 2),
        "corporate_action_events": n_events,
        "symbols_with_events": n_event_symbols,
        "existing_rows_merged": existing_rows,
        "unique_symbols_per_year": {int(k): int(v) for k, v in per_year.items()},
    }
    _merge_summary({"prices": summary}, out_dir=out_dir)
    log(f"finalize: wrote {out_path} ({len(out):,} rows)")
    return summary


def _parse_index_date(series: pd.Series) -> pd.Series:
    s = series.astype(str).str.strip()
    out = pd.to_datetime(s, format="%d-%m-%Y", errors="coerce")
    mask = out.isna()
    if mask.any():
        out.loc[mask] = pd.to_datetime(s[mask], dayfirst=True, errors="coerce")
    return out


def stage_benchmark(
    *,
    raw_index: Path = RAW_INDEX,
    benchmark_csv: Path = BENCHMARK_CSV,
    out_dir: Path = OUT_DIR,
) -> dict:
    files = sorted(glob.glob(str(raw_index / "ind_close_all_*.csv")))
    rows = []
    for f in files:
        try:
            df = pd.read_csv(f)
        except Exception:  # noqa: BLE001
            continue
        cols = {str(c).strip(): c for c in df.columns}
        name_c, date_c, close_c = cols.get("Index Name"), cols.get("Index Date"), cols.get("Closing Index Value")
        if not (name_c and date_c and close_c):
            continue
        nm = df[name_c].astype(str).str.strip().str.upper()
        for bench, aliases in (("nifty500", NIFTY500_ALIASES), ("nifty50", NIFTY50_ALIASES)):
            sel = df[nm.isin({a.upper() for a in aliases})]
            if sel.empty:
                continue
            rows.append(pd.DataFrame({
                "date": _parse_index_date(sel[date_c]),
                "benchmark": bench,
                "level": pd.to_numeric(sel[close_c], errors="coerce"),
            }))
    idx = pd.concat(rows, ignore_index=True) if rows else pd.DataFrame(columns=["date", "benchmark", "level"])
    if benchmark_csv.exists():
        csv = pd.read_csv(benchmark_csv)
        csv["date"] = pd.to_datetime(csv["date"], errors="coerce")
        csv["benchmark"] = csv["benchmark"].astype(str).str.strip().str.lower()
        csv["level"] = pd.to_numeric(csv["level"], errors="coerce")
        idx = pd.concat([idx, csv[["date", "benchmark", "level"]]], ignore_index=True)
    out_path = out_dir / "benchmark_levels.parquet"
    if out_path.exists():
        existing = pd.read_parquet(out_path, columns=["date", "benchmark", "level"])
        idx = pd.concat([existing, idx], ignore_index=True)
    idx = idx.dropna(subset=["date", "level"]).sort_values(
        ["benchmark", "date"], kind="stable"
    )
    idx = idx.drop_duplicates(["benchmark", "date"], keep="last").reset_index(drop=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    temporary = out_path.with_suffix(out_path.suffix + ".tmp")
    idx.to_parquet(temporary, index=False)
    temporary.replace(out_path)
    summary = {"path": str(out_path), "rows": int(len(idx))}
    for bench, g in idx.groupby("benchmark"):
        summary[bench] = {"rows": int(len(g)),
                          "first_date": g["date"].min().date().isoformat(),
                          "last_date": g["date"].max().date().isoformat()}
    _merge_summary({"benchmarks": summary}, out_dir=out_dir)
    log(f"benchmark: wrote {out_path} ({len(idx):,} rows)")
    return summary


def _merge_summary(part: dict, *, out_dir: Path = OUT_DIR) -> None:
    path = out_dir / "phase1_build_summary.json"
    data = json.loads(path.read_text()) if path.exists() else {"created_at": datetime.now().isoformat()}
    data.update(part)
    data["updated_at"] = datetime.now().isoformat()
    _atomic_write_text(path, json.dumps(data, indent=2, default=str))


def stage_status() -> None:
    man = _load_manifest()
    n_jobs = len(glob.glob(str(RAW_BHAVCOPY / "*.zip"))) + len(glob.glob(str(RAW_SEC / "*.csv")))
    shards = glob.glob(str(SHARD_DIR / "shard_*.parquet"))
    log(f"parsed {len(man['done'])}/{n_jobs} files into {len(shards)} shards")
    for name in ("bhavcopy_prices.parquet", "benchmark_levels.parquet"):
        p = OUT_DIR / name
        log(f"{name}: {'present' if p.exists() else 'missing'}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["parse", "finalize", "benchmark", "status"])
    ap.add_argument("--budget", type=float, default=DEFAULT_BUDGET)
    args = ap.parse_args()
    if args.stage == "parse":
        stage_parse(args.budget)
    elif args.stage == "finalize":
        stage_finalize()
    elif args.stage == "benchmark":
        stage_benchmark()
    else:
        stage_status()


if __name__ == "__main__":
    main()
