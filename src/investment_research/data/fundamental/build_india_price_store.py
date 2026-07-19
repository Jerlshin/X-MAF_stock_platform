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

Outputs under data/india_bhavcopy_stores/:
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

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[4]
RAW_NSE = ROOT / "data" / "raw" / "nse"
RAW_BHAVCOPY = RAW_NSE / "raw_bhavcopy"
RAW_SEC = RAW_NSE / "raw_sec_bhavdata"
RAW_INDEX = RAW_NSE / "raw_index_close"
BENCHMARK_CSV = RAW_NSE / "benchmark_levels.csv"
OUT_DIR = ROOT / "data" / "india_bhavcopy_stores"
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


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _f32(series: pd.Series) -> pd.Series:
    return pd.to_numeric(series, errors="coerce").astype("float32")


def _read_old_zip(path: Path) -> pd.DataFrame | None:
    with zipfile.ZipFile(path) as z:
        name = next((n for n in z.namelist() if n.lower().endswith(".csv")), None)
        if not name:
            return None
        df = pd.read_csv(z.open(name))
    df.columns = [str(c).strip().upper() for c in df.columns]
    if "SERIES" not in df.columns or "SYMBOL" not in df.columns:
        return None
    df = df[df["SERIES"].astype(str).str.strip().str.upper() == "EQ"]
    if df.empty:
        return None
    out = pd.DataFrame()
    out["date"] = pd.to_datetime(df["TIMESTAMP"], format="%d-%b-%Y", errors="coerce")
    out["symbol"] = df["SYMBOL"].astype(str).str.strip().str.upper()
    out["isin"] = df["ISIN"].astype(str).str.strip() if "ISIN" in df.columns else ""
    out["open"] = _f32(df["OPEN"])
    out["high"] = _f32(df["HIGH"])
    out["low"] = _f32(df["LOW"])
    out["close"] = _f32(df["CLOSE"])
    out["prev_close"] = _f32(df["PREVCLOSE"])
    out["volume"] = _f32(df["TOTTRDQTY"]) if "TOTTRDQTY" in df.columns else np.float32("nan")
    out["turnover"] = _f32(df["TOTTRDVAL"]) if "TOTTRDVAL" in df.columns else np.float32("nan")
    out["delivery_qty"] = np.float32("nan")
    out["delivery_pct"] = np.float32("nan")
    out["source"] = "bhavcopy"
    return out.dropna(subset=["date", "symbol", "close"])


def _read_sec_csv(path: Path) -> pd.DataFrame | None:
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


def _load_manifest() -> dict:
    if MANIFEST.exists():
        return json.loads(MANIFEST.read_text())
    return {"done": [], "shard_idx": 0}


def _save_manifest(m: dict) -> None:
    MANIFEST.write_text(json.dumps(m), encoding="utf-8")


def stage_parse(budget: float) -> None:
    SHARD_DIR.mkdir(parents=True, exist_ok=True)
    man = _load_manifest()
    done = set(man["done"])
    jobs = [(p, "old") for p in sorted(glob.glob(str(RAW_BHAVCOPY / "*.zip")))]
    jobs += [(p, "sec") for p in sorted(glob.glob(str(RAW_SEC / "*.csv")))]
    pending = [(p, k) for (p, k) in jobs if Path(p).name not in done]
    log(f"parse: {len(done)} done, {len(pending)} pending of {len(jobs)} total")
    if not pending:
        log("parse complete")
        return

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
        except Exception as exc:  # noqa: BLE001
            log(f"  parse error {Path(p).name}: {exc}")
        newly.append(Path(p).name)
        if len(buf) >= SHARD_EVERY:
            flushed += _flush(buf, man); buf = []
            done.update(newly); man["done"] = sorted(done); _save_manifest(man); newly = []
    if buf:
        flushed += _flush(buf, man)
        done.update(newly); man["done"] = sorted(done); _save_manifest(man)
    remaining = len(jobs) - len(done)
    log(f"parse: wrote {flushed} shard(s); {len(done)} done, {remaining} remaining")
    log("parse complete" if remaining == 0 else "parse incomplete - re-invoke")


def _flush(buf: list[pd.DataFrame], man: dict) -> int:
    if not buf:
        return 0
    shard = pd.concat(buf, ignore_index=True)[SHARD_COLS]
    path = SHARD_DIR / f"shard_{man['shard_idx']:04d}.parquet"
    shard.to_parquet(path, index=False)
    man["shard_idx"] += 1
    log(f"  flushed {path.name}: {len(shard):,} rows")
    return 1


def stage_finalize() -> dict:
    shards = sorted(glob.glob(str(SHARD_DIR / "shard_*.parquet")))
    if not shards:
        raise SystemExit("no shards found - run parse first")
    log(f"finalize: loading {len(shards)} shards")
    df = pd.concat((pd.read_parquet(s) for s in shards), ignore_index=True)
    log(f"  combined rows: {len(df):,}")

    isin_src = df.loc[df["isin"].astype(str).str.match(r"^IN[A-Z0-9]{10}$", na=False), ["symbol", "isin", "date"]]
    isin_src = isin_src.sort_values("date").drop_duplicates("symbol", keep="last")
    isin_map = dict(zip(isin_src["symbol"], isin_src["isin"]))
    df["isin"] = df["symbol"].map(isin_map).fillna("")
    del isin_src

    df["_pri"] = np.where(df["source"].values == "sec_bhavdata", 0, 1).astype("int8")
    df = df.sort_values(["symbol", "date", "_pri"]).drop_duplicates(["symbol", "date"], keep="first")
    df = df.drop(columns="_pri").reset_index(drop=True)
    log(f"  rows after dedup: {len(df):,} | symbols: {df['symbol'].nunique():,}")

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

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = df[PRICE_OUT_COLS].copy()
    out["symbol"] = out["symbol"].astype("category")
    out["source"] = out["source"].astype("category")
    out_path = OUT_DIR / "bhavcopy_prices.parquet"
    out.to_parquet(out_path, index=False)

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
        "unique_symbols_per_year": {int(k): int(v) for k, v in per_year.items()},
    }
    _merge_summary({"prices": summary})
    log(f"finalize: wrote {out_path} ({len(out):,} rows)")
    return summary


def _parse_index_date(series: pd.Series) -> pd.Series:
    s = series.astype(str).str.strip()
    out = pd.to_datetime(s, format="%d-%m-%Y", errors="coerce")
    mask = out.isna()
    if mask.any():
        out.loc[mask] = pd.to_datetime(s[mask], dayfirst=True, errors="coerce")
    return out


def stage_benchmark() -> dict:
    files = sorted(glob.glob(str(RAW_INDEX / "ind_close_all_*.csv")))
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
    if BENCHMARK_CSV.exists():
        csv = pd.read_csv(BENCHMARK_CSV)
        csv["date"] = pd.to_datetime(csv["date"], errors="coerce")
        csv["benchmark"] = csv["benchmark"].astype(str).str.strip().str.lower()
        csv["level"] = pd.to_numeric(csv["level"], errors="coerce")
        idx = pd.concat([idx, csv[["date", "benchmark", "level"]]], ignore_index=True)
    idx = idx.dropna(subset=["date", "level"]).sort_values(["benchmark", "date"])
    idx = idx.drop_duplicates(["benchmark", "date"], keep="last").reset_index(drop=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "benchmark_levels.parquet"
    idx.to_parquet(out_path, index=False)
    summary = {"path": str(out_path), "rows": int(len(idx))}
    for bench, g in idx.groupby("benchmark"):
        summary[bench] = {"rows": int(len(g)),
                          "first_date": g["date"].min().date().isoformat(),
                          "last_date": g["date"].max().date().isoformat()}
    _merge_summary({"benchmarks": summary})
    log(f"benchmark: wrote {out_path} ({len(idx):,} rows)")
    return summary


def _merge_summary(part: dict) -> None:
    path = OUT_DIR / "phase1_build_summary.json"
    data = json.loads(path.read_text()) if path.exists() else {"created_at": datetime.now().isoformat()}
    data.update(part)
    data["updated_at"] = datetime.now().isoformat()
    path.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")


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
