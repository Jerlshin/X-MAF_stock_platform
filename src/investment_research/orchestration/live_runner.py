"""Live/cache-aware entrypoint for the full stock orchestrator pipeline."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from investment_research.orchestration.graph import build_graph
from investment_research.agents.fundamental.lambdamart_feature_contract import get_market_contract_config
from investment_research.agents.fundamental.live_lambdamart_feature_builder import build_live_model_frame
from investment_research.agents.fundamental.model_scorer import normalize_model_market
from investment_research.agents.fundamental.peer_universe import (
    load_cached_peer_snapshots,
    merge_snapshot_universe,
)
from investment_research.data.fundamental.fetcher import FundamentalIngestionService
from investment_research.data.fundamental.market_data import MarketDataService, RegimeMarketData
from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.data.fundamental.store import SnapshotStore
from investment_research.data.fundamental.ticker_maintenance import normalize_us_ticker_universe
from investment_research.paths import CACHE_ROOT, INDIA_DATASETS_ROOT, RUNTIME_REPORT_ROOT


DEFAULT_DB_PATH = str(CACHE_ROOT / "fundamental_agent_live.sqlite")
DEFAULT_REPORT_DIR = str(RUNTIME_REPORT_ROOT / "orchestrator")
DEFAULT_TICKERS = ("GOOGL", "MSFT", "AAPL")
DEFAULT_INDIA_MODEL_FEATURE_PANEL = str(
    INDIA_DATASETS_ROOT
    / "lambdamart"
    / "v3_bhavcopy"
    / "training_inputs"
    / "lambdamart_raw_IN_prepared.parquet"
)
DEFAULT_MODEL_FEATURE_PANELS = {
    "INDIA": DEFAULT_INDIA_MODEL_FEATURE_PANEL,
}
DEFAULT_US_TICKERS = (
    "AAPL",
    "MSFT",
    "GOOGL",
    "GOOG",
    "AMZN",
    "META",
    "NVDA",
    "TSLA",
    "AVGO",
    "JPM",
    "V",
    "MA",
    "UNH",
    "LLY",
)
DEFAULT_INDIA_TICKERS = (
    "RELIANCE.NS",
    "TCS.NS",
    "HDFCBANK.NS",
    "INFY.NS",
    "ICICIBANK.NS",
    "SBIN.NS",
    "BHARTIARTL.NS",
    "LT.NS",
    "AXISBANK.NS",
    "ITC.NS",
)

COMPANY_NAME_OVERRIDES = {
    "AAPL": "Apple Inc.",
    "MSFT": "Microsoft Corp.",
    "GOOGL": "Alphabet Inc. Class A",
    "GOOG": "Alphabet Inc. Class C",
    "AMZN": "Amazon.com Inc.",
    "META": "Meta Platforms Inc.",
    "NVDA": "NVIDIA Corp.",
    "TSLA": "Tesla Inc.",
    "BRK-B": "Berkshire Hathaway Inc.",
    "JPM": "JPMorgan Chase & Co.",
    "JNJ": "Johnson & Johnson",
    "V": "Visa Inc.",
    "PG": "Procter & Gamble Co.",
    "HD": "Home Depot Inc.",
    "MA": "Mastercard Inc.",
    "UNH": "UnitedHealth Group Inc.",
    "DIS": "Walt Disney Co.",
    "ADBE": "Adobe Inc.",
    "NFLX": "Netflix Inc.",
    "CMCSA": "Comcast Corp.",
    "PEP": "PepsiCo Inc.",
    "KO": "Coca-Cola Co.",
    "INTC": "Intel Corp.",
    "CSCO": "Cisco Systems Inc.",
    "VZ": "Verizon Communications Inc.",
    "ABT": "Abbott Laboratories",
    "PFE": "Pfizer Inc.",
    "MRK": "Merck & Co.",
    "T": "AT&T Inc.",
    "XOM": "Exxon Mobil Corp.",
    "CVX": "Chevron Corp.",
    "WMT": "Walmart Inc.",
    "CRM": "Salesforce Inc.",
    "ACN": "Accenture plc",
    "AVGO": "Broadcom Inc.",
    "TXN": "Texas Instruments Inc.",
    "QCOM": "Qualcomm Inc.",
    "HON": "Honeywell International Inc.",
    "PM": "Philip Morris International Inc.",
    "LLY": "Eli Lilly and Co.",
    "COST": "Costco Wholesale Corp.",
    "MCD": "McDonald's Corp.",
    "NEE": "NextEra Energy Inc.",
    "DHR": "Danaher Corp.",
    "BMY": "Bristol Myers Squibb Co.",
    "AMGN": "Amgen Inc.",
    "IBM": "International Business Machines Corp.",
    "ORCL": "Oracle Corp.",
    "CAT": "Caterpillar Inc.",
    "GS": "Goldman Sachs Group Inc.",
    "MS": "Morgan Stanley",
    "BAC": "Bank of America Corp.",
    "WFC": "Wells Fargo & Co.",
    "C": "Citigroup Inc.",
}


@dataclass
class LivePipelineResult:
    """Return object for CLI and FastAPI callers."""

    run_id: str
    final_state: dict[str, Any]
    report_markdown: str
    report_path: Path | None
    source_status: dict[str, Any] = field(default_factory=dict)


def _compact_error(exc: Exception, limit: int = 140) -> str:
    text = " ".join(str(exc).split())
    return text[: limit - 3].rstrip() + "..." if len(text) > limit else text


def _slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-") or "run"


def normalize_market(market: str | None = "US") -> str:
    """Normalize market aliases used by CLI, FastAPI, and model scoring."""
    return normalize_model_market(market)


def _normalize_ticker_for_market(ticker: str, market: str) -> str:
    cleaned = ticker.strip().upper()
    if not cleaned:
        return ""
    if market == "INDIA" and "." not in cleaned:
        return f"{cleaned}.NS"
    return cleaned


def parse_tickers(values: Iterable[str] | str, *, market: str | None = "US") -> list[str]:
    """Normalize ticker input from CLI strings, comma groups, or JSON lists."""

    if isinstance(values, str):
        raw_values: Iterable[str] = [values]
    else:
        raw_values = values

    normalized_market = normalize_market(market)
    tickers: list[str] = []
    seen: set[str] = set()
    for raw in raw_values:
        for part in str(raw).split(","):
            ticker = _normalize_ticker_for_market(part, normalized_market)
            if ticker and ticker not in seen:
                tickers.append(ticker)
                seen.add(ticker)
    return tickers


def _load_project_us_tickers() -> list[str]:
    try:
        from investment_research.data.fundamental.datasetBuilder import US_TICKERS
    except Exception:
        return list(DEFAULT_US_TICKERS)
    update = normalize_us_ticker_universe(list(US_TICKERS))
    return update.normalized_tickers or list(DEFAULT_US_TICKERS)


def available_us_tickers() -> list[dict[str, str]]:
    """Return the project US ticker universe for UI selection."""

    return [
        {
            "symbol": ticker,
            "name": COMPANY_NAME_OVERRIDES.get(ticker, ticker),
            "label": f"{ticker} - {COMPANY_NAME_OVERRIDES.get(ticker, ticker)}",
        }
        for ticker in _load_project_us_tickers()
    ]


def _clean_text(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


def _india_rows_from_frame(frame: pd.DataFrame) -> list[dict[str, str]]:
    if "ticker" not in frame.columns:
        return []

    rows: list[dict[str, str]] = []
    deduped = frame.dropna(subset=["ticker"]).drop_duplicates(subset=["ticker"]).sort_values("ticker")
    for record in deduped.to_dict(orient="records"):
        symbol = _normalize_ticker_for_market(_clean_text(record.get("ticker")), "INDIA")
        if not symbol:
            continue
        company_name = _clean_text(record.get("company_name")) or symbol
        sector = _clean_text(record.get("sector"))
        label = f"{symbol} - {company_name}" if company_name != symbol else symbol
        if sector:
            label = f"{label} ({sector})"
        rows.append({"symbol": symbol, "name": company_name, "sector": sector, "label": label})
    return rows


def _latest_india_panel_tickers() -> list[dict[str, str]]:
    panel_path = Path(DEFAULT_INDIA_MODEL_FEATURE_PANEL)
    if not panel_path.exists():
        return []
    columns = ["rebalance_date", "ticker", "company_name", "sector"]
    try:
        frame = pd.read_parquet(panel_path, columns=columns)
    except Exception:
        frame = pd.read_parquet(panel_path)
    if "rebalance_date" in frame.columns and not frame.empty:
        frame = frame.copy()
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"], errors="coerce")
        latest = frame["rebalance_date"].max()
        if pd.notna(latest):
            frame = frame[frame["rebalance_date"].eq(latest)]
    return _india_rows_from_frame(frame)


def _membership_india_tickers() -> list[dict[str, str]]:
    membership_path = INDIA_DATASETS_ROOT / "bhavcopy_stores" / "pit_membership.parquet"
    if not membership_path.exists():
        return []
    columns = ["symbol", "company_name", "sector", "effective_to"]
    try:
        frame = pd.read_parquet(membership_path, columns=columns)
    except Exception:
        frame = pd.read_parquet(membership_path)
    if "symbol" in frame.columns and "ticker" not in frame.columns:
        frame = frame.rename(columns={"symbol": "ticker"})
    if "effective_to" in frame.columns and not frame.empty:
        frame = frame.copy()
        frame["effective_to"] = pd.to_datetime(frame["effective_to"], errors="coerce")
        latest = frame["effective_to"].max()
        if pd.notna(latest):
            frame = frame[frame["effective_to"].eq(latest)]
    return _india_rows_from_frame(frame)


def available_india_tickers() -> list[dict[str, str]]:
    """Return India tickers known to the prepared bhavcopy LambdaMART panel."""

    rows = _latest_india_panel_tickers() or _membership_india_tickers()
    if rows:
        return rows
    return [{"symbol": ticker, "name": ticker, "label": ticker} for ticker in DEFAULT_INDIA_TICKERS]


def available_market_tickers(market: str | None = "US") -> list[dict[str, str]]:
    """Return UI ticker choices for the selected market."""
    normalized_market = normalize_market(market)
    if normalized_market == "INDIA":
        return available_india_tickers()
    return available_us_tickers()


def default_model_feature_panel_for_market(market: str | None = "US") -> Path | None:
    """Return the default runtime model panel for markets that need one."""
    path = DEFAULT_MODEL_FEATURE_PANELS.get(normalize_market(market))
    if not path:
        return None
    resolved = Path(path)
    return resolved if resolved.exists() else None


def _latest_snapshot(store: SnapshotStore, ticker: str) -> FundamentalSnapshot | None:
    snapshots = store.load_latest_snapshots([ticker])
    return snapshots[0] if snapshots else None


def load_fundamental_snapshots(
    tickers: list[str],
    *,
    market: str = "US",
    db_path: str | Path = DEFAULT_DB_PATH,
    refresh_data: bool = True,
    allow_cache_fallback: bool = True,
) -> tuple[list[FundamentalSnapshot], dict[str, str], dict[str, list[str]]]:
    """Fetch live fundamentals when requested, falling back to cached snapshots."""

    store = SnapshotStore(str(db_path))
    ingestion = FundamentalIngestionService(store=store)
    snapshots: list[FundamentalSnapshot] = []
    status: dict[str, str] = {}
    errors: dict[str, list[str]] = {}

    for ticker in tickers:
        snapshot: FundamentalSnapshot | None = None
        fetch_error: str | None = None

        if refresh_data:
            try:
                snapshot = ingestion.fetch_snapshot(ticker, market=market)
                status[ticker] = f"fetched:{snapshot.as_of_date}"
            except Exception as exc:
                fetch_error = _compact_error(exc)
                status[ticker] = f"fetch_error:{fetch_error}"

        if snapshot is None and (allow_cache_fallback or not refresh_data):
            cached = _latest_snapshot(store, ticker)
            if cached is not None:
                snapshot = cached
                cache_status = f"cache:{cached.as_of_date}"
                status[ticker] = f"{status[ticker]}|{cache_status}" if ticker in status else cache_status

        if snapshot is None:
            message = "No usable fundamental snapshot."
            if fetch_error:
                message = f"{message} Live fetch failed: {fetch_error}"
            errors.setdefault(ticker, []).append(message)
            status.setdefault(ticker, "missing")
            continue

        snapshots.append(snapshot)

    return snapshots, status, errors


def _market_data_usable(market_data: RegimeMarketData, *, include_macro: bool) -> bool:
    if market_data.price_frame.empty or market_data.vix_frame.empty:
        return False
    if include_macro and market_data.macro_frame is not None and market_data.macro_frame.empty:
        return False
    return True


def load_regime_market_data(
    *,
    as_of_date: str | None = None,
    include_macro: bool = True,
    refresh_data: bool = True,
    allow_cache_fallback: bool = True,
    benchmark_symbol: str = "SPY",
    vix_symbol: str = "^VIX",
) -> RegimeMarketData:
    """Load SPY/VIX/FRED inputs with live-first and cache fallback behavior."""

    # For latest runs, let MarketDataService use its default end-date convention.
    service_as_of = None if as_of_date in (None, "", date.today().isoformat()) else as_of_date

    if refresh_data:
        fresh_service = MarketDataService(price_ttl_days=0, fred_ttl_days=0)
        fresh = fresh_service.get_regime_inputs(
            as_of_date=service_as_of,
            benchmark_symbol=benchmark_symbol,
            vix_symbol=vix_symbol,
            include_macro=include_macro,
        )
        if _market_data_usable(fresh, include_macro=include_macro) or not allow_cache_fallback:
            return fresh

    cache_service = MarketDataService(price_ttl_days=3650, fred_ttl_days=3650)
    return cache_service.get_regime_inputs(
        as_of_date=service_as_of,
        benchmark_symbol=benchmark_symbol,
        vix_symbol=vix_symbol,
        include_macro=include_macro,
    )


def load_model_feature_frame(path: str | Path | None, tickers: list[str]) -> pd.DataFrame | None:
    """Load the latest rows from an optional LambdaMART feature panel."""

    if not path:
        return None

    feature_path = Path(path)
    if not feature_path.exists():
        raise FileNotFoundError(f"Model feature panel not found: {feature_path}")

    frame = pd.read_parquet(feature_path)
    if "ticker" not in frame.columns:
        raise ValueError(f"Model feature panel is missing ticker column: {feature_path}")

    if "rebalance_date" in frame.columns:
        frame = frame.copy()
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"])
        frame = frame[frame["rebalance_date"].eq(frame["rebalance_date"].max())]

    ticker_set = set(tickers)
    frame = frame[frame["ticker"].astype(str).str.upper().isin(ticker_set)].copy()
    if frame.empty:
        raise ValueError("Model feature panel has no rows for the requested tickers.")
    return frame


@dataclass
class ModelFeatureResolution:
    """How this run obtained (or declined to obtain) a LambdaMART feature frame."""

    frame: pd.DataFrame | None = None
    source: str = "none"
    panel_path: Path | None = None
    status: str = "not_used"
    diagnostics: list[str] = field(default_factory=list)


def _build_live_regime_frame(as_of_date: pd.Timestamp) -> tuple[pd.DataFrame | None, str | None]:
    """Build the eight training-era regime columns for one as-of date."""
    from investment_research.data.fundamental.datasetBuilder import build_regime_feature_frame

    start = (as_of_date - pd.Timedelta(days=500)).date().isoformat()
    end = (as_of_date + pd.Timedelta(days=10)).date().isoformat()
    try:
        frame = build_regime_feature_frame([as_of_date], start=start, end=end)
    except Exception as exc:
        return None, _compact_error(exc)
    if frame is None or frame.empty:
        return None, "regime feature frame came back empty"
    return frame, None


def resolve_model_feature_frame(
    *,
    snapshots: list[FundamentalSnapshot],
    tickers: list[str],
    market: str,
    as_of_date: str,
    db_path: str | Path,
    explicit_panel: str | Path | None = None,
    use_live_features: bool = True,
    include_regime_features: bool = True,
) -> ModelFeatureResolution:
    """Resolve the model feature frame, preferring live features where valid.

    Precedence:
      1. An explicit panel path always wins, so backtests and reproductions stay
         pinned to a fixed file.
      2. Markets whose contract is snapshot-derivable (US) build features live
         from the requested tickers unioned with their cached sector peers.
      3. Everything else falls back to the market's prepared panel, which is as
         fresh as its last build rather than as fresh as this run.
    """
    resolution = ModelFeatureResolution()

    if explicit_panel:
        panel_path = Path(explicit_panel)
        resolution.frame = load_model_feature_frame(panel_path, tickers)
        resolution.source = "panel"
        resolution.panel_path = panel_path
        resolution.status = "loaded"
        resolution.diagnostics.append(f"data:model_feature_panel={panel_path} (explicit override)")
        return resolution

    config = get_market_contract_config(market)
    if use_live_features and config.snapshot_derivable:
        try:
            peers = load_cached_peer_snapshots(
                market=market,
                db_path=db_path,
                exclude_tickers=tickers,
            )
            universe = merge_snapshot_universe(snapshots, peers)
            regime_frame = None
            if include_regime_features:
                regime_frame, regime_error = _build_live_regime_frame(pd.Timestamp(as_of_date).normalize())
                if regime_error:
                    resolution.diagnostics.append(f"data:live_regime_features=skipped:{regime_error}")

            live = build_live_model_frame(
                universe,
                requested_tickers=tickers,
                market=market,
                as_of_date=as_of_date,
                regime_frame=regime_frame,
            )
            resolution.diagnostics.extend(f"data:{item}" for item in live.diagnostics)

            if live.is_scorable():
                resolution.frame = live.frame
                resolution.source = "live"
                resolution.status = (
                    f"live:peers={live.peer_count},coverage={live.coverage.min_row_coverage:.2f}"
                )
                return resolution

            # Coverage too thin to trust. Fall through to the prepared panel
            # rather than scoring the model on mostly-missing features.
            resolution.status = (
                f"live_rejected:coverage={live.coverage.min_row_coverage:.2f}"
                f",peers={live.peer_count}"
            )
        except Exception as exc:
            resolution.status = f"live_error:{_compact_error(exc)}"
            resolution.diagnostics.append(f"data:live_model_features=error:{_compact_error(exc)}")

    fallback_panel = default_model_feature_panel_for_market(market)
    if fallback_panel is None:
        resolution.diagnostics.append(f"data:model_feature_panel=unavailable ({resolution.status})")
        return resolution

    try:
        resolution.frame = load_model_feature_frame(fallback_panel, tickers)
        resolution.source = "panel"
        resolution.panel_path = fallback_panel
        resolution.status = "panel_fallback" if resolution.status.startswith("live") else "loaded"
        resolution.diagnostics.append(
            f"data:model_feature_panel={fallback_panel} (prepared panel; not refreshed by this run)"
        )
    except Exception as exc:
        resolution.status = f"skipped:{_compact_error(exc)}"
        resolution.diagnostics.append(f"data:model_feature_panel=skipped:{_compact_error(exc)}")

    return resolution


def _make_run_id(tickers: list[str]) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return _slug(f"live-{stamp}-{'-'.join(tickers[:8])}")


def _save_report(report_markdown: str, *, report_dir: str | Path, run_id: str) -> Path:
    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_slug(run_id)}.md"
    path.write_text(report_markdown, encoding="utf-8")
    return path


def run_live_pipeline(
    tickers: Iterable[str] | str,
    *,
    market: str = "US",
    horizon: str = "long_term",
    as_of_date: str | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
    report_dir: str | Path = DEFAULT_REPORT_DIR,
    refresh_data: bool = True,
    allow_cache_fallback: bool = True,
    include_macro: bool = True,
    model_feature_panel: str | Path | None = None,
    use_live_model_features: bool = True,
    sentiment_lookback_days: int = 7,
    enable_llm_explanations: bool = False,
    ollama_model: str | None = None,
    save_report: bool = True,
) -> LivePipelineResult:
    """Run ingestion, analysis, combination, and report generation."""

    normalized_market = normalize_market(market)
    normalized_tickers = parse_tickers(tickers, market=normalized_market)
    if not normalized_tickers:
        raise ValueError("At least one ticker is required.")
    if not 1 <= sentiment_lookback_days <= 30:
        raise ValueError("sentiment_lookback_days must be between 1 and 30.")

    resolved_as_of = as_of_date or date.today().isoformat()
    run_id = _make_run_id(normalized_tickers)

    snapshots, fundamental_status, initial_errors = load_fundamental_snapshots(
        normalized_tickers,
        market=normalized_market,
        db_path=db_path,
        refresh_data=refresh_data,
        allow_cache_fallback=allow_cache_fallback,
    )
    if not snapshots:
        raise RuntimeError("No fundamental snapshots were available for the selected tickers.")

    regime_data = load_regime_market_data(
        as_of_date=as_of_date,
        include_macro=include_macro,
        refresh_data=refresh_data,
        allow_cache_fallback=allow_cache_fallback,
    )

    model_features = resolve_model_feature_frame(
        snapshots=snapshots,
        tickers=normalized_tickers,
        market=normalized_market,
        as_of_date=resolved_as_of,
        db_path=db_path,
        explicit_panel=model_feature_panel,
        use_live_features=use_live_model_features,
        include_regime_features=include_macro,
    )
    model_feature_frame = model_features.frame

    diagnostics = [f"data:fundamental:{ticker}={status}" for ticker, status in sorted(fundamental_status.items())]
    diagnostics.extend(f"data:regime:{source}={status}" for source, status in sorted(regime_data.source_status.items()))
    diagnostics.extend(model_features.diagnostics)

    state = {
        "run_id": run_id,
        "as_of_date": resolved_as_of,
        "horizon": horizon,
        "market": normalized_market,
        "tickers": normalized_tickers,
        "fundamental_snapshots": snapshots,
        "model_feature_frame": model_feature_frame,
        "sentiment_lookback_days": sentiment_lookback_days,
        "text_corpus_stream": {},
        "regime_price_frame": regime_data.price_frame,
        "regime_vix_frame": regime_data.vix_frame,
        "regime_macro_frame": regime_data.macro_frame,
        "enable_combiner_llm_explanations": enable_llm_explanations,
        "combiner_ollama_model": ollama_model or "",
        "diagnostics": diagnostics,
        "errors": initial_errors,
    }

    final_state = build_graph().invoke(state)
    report_markdown = final_state.get("report_markdown", "")
    report_path = _save_report(report_markdown, report_dir=report_dir, run_id=run_id) if save_report else None
    source_status = {
        "market": normalized_market,
        "fundamentals": fundamental_status,
        "sentiment": final_state.get("ingestion_status", {}),
        "regime": regime_data.source_status,
        "model_feature_panel": (
            str(model_features.panel_path) if model_features.panel_path is not None else None
        ),
        "model_feature_panel_status": model_features.status,
        "model_feature_source": model_features.source,
    }
    final_state["source_status"] = source_status
    final_state["report_path"] = str(report_path) if report_path else None

    return LivePipelineResult(
        run_id=run_id,
        final_state=final_state,
        report_markdown=report_markdown,
        report_path=report_path,
        source_status=source_status,
    )
