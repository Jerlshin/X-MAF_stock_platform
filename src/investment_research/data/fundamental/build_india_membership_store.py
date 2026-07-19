"""Phase 2 interim India membership/universe store builder.

Produces data/india_bhavcopy_stores/pit_membership.parquet, the universe table
required by datasetBuilder's --price-provider bhavcopy path.

This is the INTERIM, survivorship-safe universe described in Plan v2 (Blocker B):
true historical Nifty 500 constituents are not yet sourced, so the universe is a
point-in-time liquidity screen. For each rebalance date (last business day of
Mar/Jun/Sep/Dec) we rank symbols by trailing median daily turnover and keep the
top N that traded on enough days. Because eligibility uses only past trading, a
symbol that later delists simply stops appearing -- no look-ahead, no survivorship
inflation. Phase 3 will swap this for true index membership and compare.

Sector/company/ISIN metadata is merged from the current Nifty 500 list where the
symbol matches (current members only); others are left Unknown/blank.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[4]
STORE_DIR = ROOT / "data" / "india_bhavcopy_stores"
PRICE_STORE = STORE_DIR / "bhavcopy_prices.parquet"
NIFTY500_LIST = ROOT / "data" / "raw" / "nse" / "current" / "ind_nifty500list.csv"
OUT_PATH = STORE_DIR / "pit_membership.parquet"

START = "2013-03-31"
END = "2025-06-30"
REBALANCE_MONTHS = [3, 6, 9, 12]   # quarter_end
TOP_N = 500
LOOKBACK_DAYS = 95                 # ~63 trading days
MIN_TRADED_DAYS = 40
ACTIVE_TOL_DAYS = 7


def rebalance_dates(start: str, end: str, months: list[int]) -> list[pd.Timestamp]:
    """Replicates datasetBuilder.get_rebalance_dates (last business day of month)."""
    out, cur = [], datetime.strptime(start, "%Y-%m-%d").replace(day=1)
    end_dt = datetime.strptime(end, "%Y-%m-%d")
    start_dt = datetime.strptime(start, "%Y-%m-%d")
    while cur <= end_dt:
        if cur.month in months:
            if cur.month == 12:
                last = cur.replace(day=31)
            else:
                last = (cur.replace(month=cur.month + 1, day=1) - timedelta(days=1))
            # roll back to a business day
            while last.weekday() >= 5:
                last -= timedelta(days=1)
            if start_dt <= last <= end_dt:
                out.append(pd.Timestamp(last))
        cur = (cur.replace(day=1) + timedelta(days=32)).replace(day=1)
    return sorted(set(out))


def load_metadata() -> pd.DataFrame:
    if not NIFTY500_LIST.exists():
        return pd.DataFrame(columns=["symbol", "company_name", "industry", "isin"])
    df = pd.read_csv(NIFTY500_LIST)
    df.columns = [c.strip() for c in df.columns]
    return pd.DataFrame({
        "symbol": df["Symbol"].astype(str).str.strip().str.upper(),
        "company_name": df.get("Company Name", "").astype(str).str.strip(),
        "industry": df.get("Industry", "").astype(str).str.strip(),
        "isin": df.get("ISIN Code", "").astype(str).str.strip(),
    })


def main() -> None:
    print("loading price store (subset columns) ...", flush=True)
    px = pd.read_parquet(PRICE_STORE, columns=["date", "symbol", "turnover", "close"])
    px["date"] = pd.to_datetime(px["date"])
    px["symbol"] = px["symbol"].astype(str).str.upper()

    meta = load_metadata()
    meta_by_symbol = meta.set_index("symbol").to_dict("index") if not meta.empty else {}
    # one ISIN per symbol from the price store as fallback
    isin_px = (px.assign(_i=px["symbol"])  # placeholder; ISIN not in subset, use meta only
               )

    dates = rebalance_dates(START, END, REBALANCE_MONTHS)
    print(f"rebalance dates: {len(dates)} ({dates[0].date()} .. {dates[-1].date()})", flush=True)

    rows = []
    px = px.sort_values("date")
    for i, d in enumerate(dates):
        nxt = dates[i + 1] if i + 1 < len(dates) else d + pd.DateOffset(months=3)
        win = px[(px["date"] > d - pd.Timedelta(days=LOOKBACK_DAYS)) & (px["date"] <= d)]
        if win.empty:
            continue
        agg = win.groupby("symbol").agg(
            traded_days=("close", "size"),
            med_turnover=("turnover", "median"),
            last_date=("date", "max"),
        )
        elig = agg[(agg["traded_days"] >= MIN_TRADED_DAYS)
                   & (agg["last_date"] >= d - pd.Timedelta(days=ACTIVE_TOL_DAYS))]
        top = elig.sort_values("med_turnover", ascending=False).head(TOP_N)
        for sym in top.index:
            m = meta_by_symbol.get(sym, {})
            rows.append({
                "symbol": sym,
                "nse_symbol": sym,
                "isin": m.get("isin", ""),
                "company_name": m.get("company_name", ""),
                "industry": m.get("industry", ""),
                "source_sector": m.get("industry", ""),
                "sector": m.get("industry", "") or "Unknown",
                "index_name": "LIQUID_TOP500_INTERIM",
                "bse_code": "",
                "effective_from": d,
                "effective_to": nxt,
            })
        if (i + 1) % 10 == 0:
            print(f"  processed {i + 1}/{len(dates)} dates, rows so far {len(rows):,}", flush=True)

    out = pd.DataFrame(rows)
    STORE_DIR.mkdir(parents=True, exist_ok=True)
    out.to_parquet(OUT_PATH, index=False)

    n_unknown = int((out["sector"] == "Unknown").sum())
    summary = {
        "path": str(OUT_PATH),
        "rows": int(len(out)),
        "rebalance_dates": len(dates),
        "first_date": dates[0].date().isoformat(),
        "last_date": dates[-1].date().isoformat(),
        "unique_symbols": int(out["symbol"].nunique()),
        "avg_universe_per_date": round(len(out) / max(len(dates), 1), 1),
        "unknown_sector_pct": round(n_unknown / max(len(out), 1) * 100, 2),
        "isin_coverage_pct": round(float((out["isin"].astype(str).str.len() > 0).mean()) * 100, 2),
    }
    (STORE_DIR / "membership_build_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    main()
