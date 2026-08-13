"""Live/cache-aware entrypoint for the full stock orchestrator pipeline."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import pandas as pd

from investment_research.orchestration.graph import build_graph
from investment_research.orchestration.metrics import finalize_run_metrics, record_stage_duration
from investment_research.orchestration.combiner.label_policy import LabelPolicyStore
from investment_research.orchestration.run_manifest import (
    build_manifest,
    canonical_scoring_payload,
    content_digest,
    load_manifest,
    save_manifest,
    state_from_manifest,
)
from investment_research.agents.fundamental.lambdamart_feature_contract import get_market_contract_config
from investment_research.agents.fundamental.live_india_feature_builder import build_live_india_model_frame
from investment_research.agents.fundamental.live_lambdamart_feature_builder import build_live_model_frame
from investment_research.agents.fundamental.model_scorer import normalize_model_market
from investment_research.agents.fundamental.peer_universe import (
    load_cached_market_snapshots,
    load_cached_peer_snapshots,
    merge_snapshot_universe,
)
from investment_research.data.fundamental.fetcher import FundamentalIngestionService
from investment_research.data.fundamental.fmp import (
    FMPStableClient,
    FMPYFinanceClientAdapter,
    fmp_fallback_needed,
    merge_fundamental_snapshots,
)
from investment_research.data.fundamental.market_data import MarketDataService, RegimeMarketData
from investment_research.data.fundamental.schemas import FundamentalSnapshot
from investment_research.data.fundamental.store import SnapshotStore
from investment_research.data.fundamental.ticker_maintenance import normalize_us_ticker_universe
from investment_research.data.ownership.signals import build_ownership_overlay
from investment_research.data.ownership.store import OwnershipStore
from investment_research.data.ownership.india.nse import NseOwnershipFetcher
from investment_research.data.screener_import.store import (
    DEFAULT_SCREENER_IMPORT_DB_PATH,
    ScreenerImportStore,
    apply_imported_shareholding,
    merge_snapshot_with_import,
)
from investment_research.data.model_integrity import (
    ModelSafetyPolicy,
    RuntimeModelSafety,
    assess_runtime_model_frame,
    load_model_safety_policy,
)
from investment_research.data.ingestion.coverage import IndiaCoverageReport
from investment_research.orchestration.reports.view_models import normalize_report_audience
from investment_research.paths import (
    CACHE_ROOT,
    INDIA_DATASETS_ROOT,
    RUNTIME_REPORT_ROOT,
    US_DATASETS_ROOT,
)


DEFAULT_DB_PATH = str(CACHE_ROOT / "fundamental_agent_live.sqlite")
DEFAULT_REPORT_DIR = str(RUNTIME_REPORT_ROOT / "orchestrator")
DEFAULT_OWNERSHIP_DB_PATH = str(CACHE_ROOT / "ownership_live.sqlite")
DEFAULT_TICKERS = ("GOOGL", "MSFT", "AAPL")
DEFAULT_INDIA_MODEL_FEATURE_PANEL = str(
    INDIA_DATASETS_ROOT
    / "lambdamart"
    / "v3_bhavcopy"
    / "training_inputs"
    / "lambdamart_raw_IN_prepared.parquet"
)
DEFAULT_US_MODEL_FEATURE_PANEL = str(
    US_DATASETS_ROOT
    / "lambdamart"
    / "v2_sector_regime"
    / "lambdamart_raw_US.parquet"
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

# These named reference groups make the UI's index filter useful without a
# network request. They are intentionally intersected with the project's model
# universe, so the sidebar never offers a stock that the pipeline cannot score.
US_DOW_30_TICKERS = frozenset(
    {
        "AAPL", "AMGN", "AMZN", "AXP", "BA", "CAT", "CRM", "CSCO", "CVX", "DIS",
        "GS", "HD", "HON", "IBM", "JNJ", "JPM", "KO", "MCD", "MMM", "MRK", "MSFT",
        "NKE", "NVDA", "PG", "SHW", "TRV", "UNH", "V", "VZ", "WMT",
    }
)
US_NASDAQ_100_TICKERS = frozenset(
    {
        "AAPL", "ADBE", "ADI", "ADP", "ADSK", "AEP", "AMD", "AMGN", "AMZN", "AVGO",
        "AXON", "BKNG", "CDNS", "CHTR", "CMCSA", "COST", "CSCO", "CSGP", "CSX",
        "CTAS", "CTSH", "EA", "EXC", "FAST", "FTNT", "GILD", "GOOG", "GOOGL", "HON",
        "IDXX", "INTC", "INTU", "ISRG", "KLAC", "LIN", "LRCX", "LULU", "MAR", "MDLZ",
        "META", "MNST", "MSFT", "MU", "NFLX", "NVDA", "ODFL", "ON", "ORLY", "PAYX",
        "PCAR", "PEP", "QCOM", "REGN", "ROP", "ROST", "SBUX", "SNPS", "TSLA", "VRSK",
        "VRTX", "XEL",
    }
)
INDIA_NIFTY_50_TICKERS = frozenset(
    {
        "ADANIENT.NS", "ADANIPORTS.NS", "APOLLOHOSP.NS", "ASIANPAINT.NS",
        "AXISBANK.NS", "BAJAJ-AUTO.NS", "BAJFINANCE.NS", "BAJAJFINSV.NS", "BEL.NS",
        "BHARTIARTL.NS", "BPCL.NS", "BRITANNIA.NS", "CIPLA.NS", "COALINDIA.NS",
        "DRREDDY.NS", "EICHERMOT.NS", "ETERNAL.NS", "GRASIM.NS", "HCLTECH.NS",
        "HDFCBANK.NS", "HDFCLIFE.NS", "HEROMOTOCO.NS", "HINDALCO.NS", "HINDUNILVR.NS",
        "ICICIBANK.NS", "INDUSINDBK.NS", "INFY.NS", "ITC.NS", "JIOFIN.NS",
        "JSWSTEEL.NS", "KOTAKBANK.NS", "LT.NS", "M&M.NS", "MARUTI.NS",
        "NESTLEIND.NS", "NTPC.NS", "ONGC.NS", "POWERGRID.NS", "RELIANCE.NS",
        "SBILIFE.NS", "SBIN.NS", "SHRIRAMFIN.NS", "SUNPHARMA.NS", "TATACONSUM.NS",
        "TATAMOTORS.NS", "TATASTEEL.NS", "TCS.NS", "TECHM.NS", "TITAN.NS",
        "TRENT.NS", "ULTRACEMCO.NS", "WIPRO.NS",
    }
)
INDIA_NIFTY_BANK_TICKERS = frozenset(
    {
        "AUBANK.NS", "AXISBANK.NS", "BANDHANBNK.NS", "BANKBARODA.NS", "FEDERALBNK.NS",
        "HDFCBANK.NS", "ICICIBANK.NS", "IDFCFIRSTB.NS", "INDUSINDBK.NS",
        "KOTAKBANK.NS", "PNB.NS", "SBIN.NS",
    }
)
INDIA_NIFTY_IT_TICKERS = frozenset(
    {
        "COFORGE.NS", "HCLTECH.NS", "INFY.NS", "LTIM.NS", "LTTS.NS", "MPHASIS.NS",
        "PERSISTENT.NS", "TCS.NS", "TECHM.NS", "WIPRO.NS",
    }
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
    report_pdf_path: Path | None = None
    manifest_path: Path | None = None
    source_status: dict[str, Any] = field(default_factory=dict)


def _compact_error(exc: Exception, limit: int = 140) -> str:
    text = " ".join(str(exc).split())
    return text[: limit - 3].rstrip() + "..." if len(text) > limit else text


def _known_by_datetime(value: str | None) -> datetime:
    text = str(value or date.today().isoformat()).strip()
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        if parsed.date() == date.today():
            return datetime.now(timezone.utc)
        parsed = parsed.replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def prepare_india_coverage(
    tickers: list[str],
    *,
    as_of_date: str,
    horizon: str,
    refresh: bool,
    include_macro: bool = True,
    coordinator: Any | None = None,
) -> IndiaCoverageReport:
    """Run the India preflight before any graph input loader."""

    settings = getattr(coordinator, "settings", None)
    if coordinator is None:
        from investment_research.config.india_data import load_india_data_settings
        from investment_research.data.ingestion.india_coordinator import IndiaIngestionCoordinator
        from investment_research.data.ingestion.india_pipeline import ensure_database_schema
        from investment_research.data.providers.india.indianapi_client import IndianApiClient
        from investment_research.data.store.engine import get_engine
        from investment_research.data.store.repositories.lineage import RawPayloadRepository

        engine = get_engine()
        ensure_database_schema(engine)
        settings = load_india_data_settings()
        client = (
            IndianApiClient(settings, raw_payload_repository=RawPayloadRepository(engine))
            if refresh and settings.indian_api_available and str(as_of_date)[:10] == date.today().isoformat()
            else None
        )
        coordinator = IndiaIngestionCoordinator(engine=engine, client=client, settings=settings)
    requirements = {
        "daily_bars", "fundamentals", "ownership", "company_evidence",
        "transcripts", "regime_indices",
    }
    if include_macro:
        requirements.add("regime_macro")
    report = coordinator.ensure_coverage(
        tickers,
        _known_by_datetime(as_of_date),
        horizon,
        requirements,
        refresh,
    )
    circuit = getattr(getattr(coordinator, "client", None), "circuit_diagnostics", None)
    if isinstance(circuit, dict):
        report.supplementary_sources["indianapi_circuit"] = dict(circuit)
    if settings is not None and settings.supplementary_exa_enabled:
        if refresh:
            try:
                from investment_research.data.ingestion.india_web_evidence import (
                    IndiaWebEvidenceIngestor,
                )

                statuses = IndiaWebEvidenceIngestor(
                    repository=coordinator.evidence,
                ).refresh(
                    tickers,
                    as_of=_known_by_datetime(as_of_date),
                    lookback_days=settings.supplementary_exa_lookback_days,
                )
                report.supplementary_sources["exa"] = {
                    "status": "completed",
                    "tickers": {
                        ticker: status.as_dict() for ticker, status in sorted(statuses.items())
                    },
                }
            except Exception as exc:
                report.supplementary_sources["exa"] = {
                    "status": "error",
                    "reason": _compact_error(exc),
                }
        else:
            report.supplementary_sources["exa"] = {
                "status": "cache_only",
                "reason": "historical or refresh-disabled run; normalized stored evidence is reused",
            }
    else:
        report.supplementary_sources["exa"] = {
            "status": "disabled",
            "reason": "INVESTMENT_RESEARCH_ENABLE_EXA is not enabled",
        }
    return report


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


def _clean_text(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip()


@lru_cache(maxsize=1)
def _latest_us_sector_by_ticker() -> dict[str, str]:
    """Return sectors from the latest prepared US model rebalance."""

    panel_path = Path(DEFAULT_US_MODEL_FEATURE_PANEL)
    if not panel_path.exists():
        return {}
    try:
        frame = pd.read_parquet(panel_path, columns=["rebalance_date", "ticker", "sector"])
    except Exception:
        return {}
    if frame.empty or "ticker" not in frame.columns:
        return {}
    if "rebalance_date" in frame.columns:
        frame = frame.copy()
        frame["rebalance_date"] = pd.to_datetime(frame["rebalance_date"], errors="coerce")
        latest = frame["rebalance_date"].max()
        if pd.notna(latest):
            frame = frame[frame["rebalance_date"].eq(latest)]
    return {
        _clean_text(record.get("ticker")).upper(): _clean_text(record.get("sector"))
        for record in frame.drop_duplicates(subset=["ticker"], keep="last").to_dict(orient="records")
        if _clean_text(record.get("ticker"))
    }


def _reference_indices(symbol: str, market: str) -> list[str]:
    if market == "INDIA":
        indices = ["India Liquid Top 500"]
        if symbol in INDIA_NIFTY_50_TICKERS:
            indices.append("NIFTY 50")
        if symbol in INDIA_NIFTY_BANK_TICKERS:
            indices.append("NIFTY Bank")
        if symbol in INDIA_NIFTY_IT_TICKERS:
            indices.append("NIFTY IT")
        return indices

    indices = ["S&P 500"]
    if symbol in US_NASDAQ_100_TICKERS:
        indices.append("Nasdaq 100")
    if symbol in US_DOW_30_TICKERS:
        indices.append("Dow Jones 30")
    return indices


def available_us_tickers() -> list[dict[str, Any]]:
    """Return the project US ticker universe and UI filter metadata."""

    sectors = _latest_us_sector_by_ticker()
    return [
        {
            "symbol": ticker,
            "name": COMPANY_NAME_OVERRIDES.get(ticker, ticker),
            "sector": sectors.get(ticker, ""),
            "indices": _reference_indices(ticker, "US"),
            "label": f"{ticker} - {COMPANY_NAME_OVERRIDES.get(ticker, ticker)}",
        }
        for ticker in _load_project_us_tickers()
    ]


def _india_rows_from_frame(frame: pd.DataFrame) -> list[dict[str, Any]]:
    if "ticker" not in frame.columns:
        return []

    rows: list[dict[str, Any]] = []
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
        rows.append(
            {
                "symbol": symbol,
                "name": company_name,
                "sector": sector,
                "indices": _reference_indices(symbol, "INDIA"),
                "label": label,
            }
        )
    return rows


def _latest_india_panel_tickers() -> list[dict[str, Any]]:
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


def _membership_india_tickers() -> list[dict[str, Any]]:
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


def available_india_tickers() -> list[dict[str, Any]]:
    """Return India tickers known to the prepared bhavcopy LambdaMART panel."""

    rows = _latest_india_panel_tickers() or _membership_india_tickers()
    if rows:
        return rows
    return [
        {
            "symbol": ticker,
            "name": ticker,
            "sector": "",
            "indices": _reference_indices(ticker, "INDIA"),
            "label": ticker,
        }
        for ticker in DEFAULT_INDIA_TICKERS
    ]


def available_market_tickers(market: str | None = "US") -> list[dict[str, Any]]:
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


def _latest_snapshot(
    store: SnapshotStore,
    ticker: str,
    *,
    known_by: str | None = None,
) -> FundamentalSnapshot | None:
    return store.load_latest_snapshot(ticker, known_by=known_by)


def load_fundamental_snapshots(
    tickers: list[str],
    *,
    market: str = "US",
    db_path: str | Path = DEFAULT_DB_PATH,
    refresh_data: bool = True,
    allow_cache_fallback: bool = True,
    screener_import_db_path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH,
    as_of_date: str | None = None,
) -> tuple[list[FundamentalSnapshot], dict[str, str], dict[str, list[str]]]:
    """Fetch live fundamentals when requested, falling back to cached snapshots."""

    store = SnapshotStore(str(db_path))
    repository_snapshots: dict[str, FundamentalSnapshot] = {}
    if str(market).strip().upper() == "INDIA":
        try:
            from investment_research.data.adapters.india_fundamental import IndiaFundamentalAdapter

            known_by = _known_by_datetime(as_of_date)
            use_current_symbol_metadata = (
                str(as_of_date or date.today().isoformat())[:10] == date.today().isoformat()
            )
            repository_snapshots = {
                item.ticker: item
                for item in IndiaFundamentalAdapter(
                    allow_current_symbol_metadata=use_current_symbol_metadata
                ).snapshots(tickers, known_by=known_by)
            }
        except Exception:
            repository_snapshots = {}
    screener_store = None
    if str(market).strip().upper() == "INDIA" and Path(screener_import_db_path).exists():
        screener_store = ScreenerImportStore(screener_import_db_path)
    # Provider precedence is deterministic: yfinance -> FMP Stable -> an
    # authorized operator-imported Screener file.  The fetcher-level import is
    # disabled here so the live provider gets the first opportunity to fill a
    # primary-provider gap.
    ingestion = FundamentalIngestionService(
        store=store,
        screener_store=screener_store,
        enable_screener_fallback=False,
    )
    fmp_client = FMPStableClient.from_environment() if refresh_data else None
    fmp_ingestion = (
        FundamentalIngestionService(
            store=store,
            client=FMPYFinanceClientAdapter(fmp_client, market),
            enable_screener_fallback=False,
        )
        if fmp_client is not None
        else None
    )
    snapshots: list[FundamentalSnapshot] = []
    status: dict[str, str] = {}
    errors: dict[str, list[str]] = {}

    for ticker in tickers:
        snapshot: FundamentalSnapshot | None = repository_snapshots.get(ticker)
        repository_loaded = snapshot is not None
        fetch_error: str | None = None
        if repository_loaded:
            status[ticker] = f"india_store:{snapshot.as_of_date}"

        if refresh_data and snapshot is None:
            try:
                snapshot = ingestion.fetch_snapshot(
                    ticker,
                    market=market,
                    as_of_date=as_of_date,
                    persist=False,
                )
                status[ticker] = f"fetched:{snapshot.as_of_date}"
            except Exception as exc:
                fetch_error = _compact_error(exc)
                status[ticker] = f"fetch_error:{fetch_error}"

        if (
            refresh_data
            and fmp_ingestion is not None
            and not repository_loaded
            and (snapshot is None or fmp_fallback_needed(snapshot))
        ):
            try:
                fmp_snapshot = fmp_ingestion.fetch_snapshot(
                    ticker,
                    market=market,
                    as_of_date=as_of_date,
                    persist=False,
                )
                if snapshot is None:
                    snapshot = fmp_snapshot
                    status[ticker] = f"fmp_primary:{snapshot.as_of_date}"
                else:
                    snapshot, fmp_fields = merge_fundamental_snapshots(
                        snapshot,
                        fmp_snapshot,
                    )
                    if fmp_fields:
                        status[ticker] = (
                            f"{status.get(ticker, 'fetched')}|"
                            f"fmp_fallback:{len(fmp_fields)}"
                        )
                    else:
                        status[ticker] = (
                            f"{status.get(ticker, 'fetched')}|fmp_no_additional_fields"
                        )
            except Exception as exc:
                fmp_error = _compact_error(exc)
                status[ticker] = (
                    f"{status.get(ticker, 'fetch_error')}|fmp_error:{fmp_error}"
                )

        if snapshot is None and (allow_cache_fallback or not refresh_data):
            cached = _latest_snapshot(store, ticker, known_by=as_of_date)
            if cached is not None:
                snapshot = cached
                cache_status = f"cache:{cached.as_of_date}"
                status[ticker] = f"{status[ticker]}|{cache_status}" if ticker in status else cache_status

        if (
            snapshot is not None
            and screener_store is not None
            and "screener_import" not in snapshot.source_freshness
        ):
            snapshot, _ = merge_snapshot_with_import(
                snapshot,
                screener_store,
                known_by=snapshot.as_of_date,
            )

        if snapshot is not None:
            import_status = snapshot.source_freshness.get("screener_import")
            if isinstance(import_status, dict):
                fallback_count = len(import_status.get("fallback_fields") or [])
                diagnostic_count = len(import_status.get("diagnostics") or [])
                if fallback_count:
                    status[ticker] = f"{status.get(ticker, 'loaded')}|screener_import_fallback:{fallback_count}"
                elif diagnostic_count:
                    status[ticker] = f"{status.get(ticker, 'loaded')}|screener_import_diagnostics:{diagnostic_count}"
            if refresh_data:
                store.save_snapshot(snapshot)

        if snapshot is None:
            message = "No usable fundamental snapshot."
            if fetch_error:
                message = f"{message} Live fetch failed: {fetch_error}"
            errors.setdefault(ticker, []).append(message)
            status.setdefault(ticker, "missing")
            continue

        snapshots.append(snapshot)

    return snapshots, status, errors


def _market_data_usable(
    market_data: RegimeMarketData,
    *,
    require_macro: bool,
) -> bool:
    if market_data.price_frame.empty or market_data.vix_frame.empty:
        return False
    if require_macro and (market_data.macro_frame is None or market_data.macro_frame.empty):
        return False
    return True


def load_regime_market_data(
    *,
    market: str = "US",
    as_of_date: str | None = None,
    include_macro: bool = True,
    refresh_data: bool = True,
    allow_cache_fallback: bool = True,
    benchmark_symbol: str | None = None,
    vix_symbol: str | None = None,
) -> RegimeMarketData:
    """Load market-native regime inputs with live-first/cache fallback behavior.

    India deliberately never substitutes US rates when an RBI/DBIE export is
    unavailable. Its rate and macro-growth regimes remain UNKNOWN instead.
    """

    normalized_market = normalize_market(market)
    if normalized_market == "INDIA":
        try:
            from investment_research.data.adapters.india_regime import IndiaRegimeAdapter

            stored = IndiaRegimeAdapter().load(
                known_by=_known_by_datetime(as_of_date),
                include_macro=include_macro,
            )
            if stored is not None and _market_data_usable(stored, require_macro=False):
                return stored
            return RegimeMarketData(
                price_frame=pd.DataFrame(),
                vix_frame=pd.DataFrame(),
                macro_frame=None,
                source_status={
                    "benchmark": "missing:india_store",
                    "volatility": "missing:india_store",
                    "macro": "missing:rbi_dbie" if include_macro else "disabled:caller",
                },
            )
        except Exception as exc:
            reason = _compact_error(exc)
            return RegimeMarketData(
                price_frame=pd.DataFrame(),
                vix_frame=pd.DataFrame(),
                macro_frame=None,
                source_status={
                    "benchmark": f"error:india_store:{reason}",
                    "volatility": f"error:india_store:{reason}",
                    "macro": f"error:india_store:{reason}" if include_macro else "disabled:caller",
                },
            )

    # For latest runs, let MarketDataService use its default end-date convention.
    service_as_of = None if as_of_date in (None, "", date.today().isoformat()) else as_of_date
    require_macro = bool(include_macro and normalized_market == "US")

    if refresh_data:
        fresh_service = MarketDataService(price_ttl_days=0, fred_ttl_days=0)
        fresh = fresh_service.get_regime_inputs(
            as_of_date=service_as_of,
            market=normalized_market,
            benchmark_symbol=benchmark_symbol,
            vix_symbol=vix_symbol,
            include_macro=include_macro,
        )
        if _market_data_usable(fresh, require_macro=require_macro) or not allow_cache_fallback:
            return fresh

    cache_service = MarketDataService(price_ttl_days=3650, fred_ttl_days=3650)
    return cache_service.get_regime_inputs(
        as_of_date=service_as_of,
        market=normalized_market,
        benchmark_symbol=benchmark_symbol,
        vix_symbol=vix_symbol,
        include_macro=include_macro,
    )


def load_model_feature_frame(
    path: str | Path | None,
    tickers: list[str],
    *,
    as_of_date: str | date | pd.Timestamp | None = None,
) -> pd.DataFrame | None:
    """Load the latest rows on or before a decision date from a feature panel."""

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
        if as_of_date is not None:
            decision_date = pd.Timestamp(as_of_date).normalize()
            frame = frame[frame["rebalance_date"].dt.normalize().le(decision_date)]
            if frame.empty:
                raise ValueError(
                    f"Model feature panel has no rows on or before {decision_date.date().isoformat()}."
                )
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
    safety: RuntimeModelSafety | None = None
    price_frames: dict[str, pd.DataFrame] = field(default_factory=dict)


def _apply_model_safety(
    resolution: ModelFeatureResolution,
    frame: pd.DataFrame | None,
    *,
    market: str,
    as_of_date: str,
    policy: ModelSafetyPolicy,
) -> bool:
    """Attach a safety decision and clear the frame when any blocker fires."""

    safety = assess_runtime_model_frame(
        frame,
        market=market,
        decision_date=as_of_date,
        policy=policy,
    )
    resolution.safety = safety
    if safety.allowed:
        scorable = frame
        if safety.unscorable_rows and frame is not None:
            # Per-row disqualifications (currently: no point-in-time ownership
            # evidence) remove just those rows. The rest of the batch is still
            # scorable, so one ticker no longer disables the model for all.
            scorable = frame.drop(index=list(safety.unscorable_rows), errors="ignore")
            resolution.diagnostics.append(
                "data:model_feature_rows_dropped="
                f"{len(safety.unscorable_rows)}:missing_ownership_evidence"
            )
        resolution.frame = scorable
        resolution.diagnostics.append(
            "data:model_feature_safety=allowed:"
            f"artifact={safety.artifact_status},latest={safety.latest_rebalance_date},"
            f"age_days={safety.panel_age_days}"
        )
        return True

    codes = ",".join(safety.finding_codes) or "unclassified"
    resolution.frame = None
    resolution.source = "none"
    resolution.status = f"quarantined:{codes}"
    resolution.diagnostics.append(
        "data:model_feature_safety=quarantined:"
        f"artifact={safety.artifact_status},findings={codes}"
    )
    return False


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
    ownership_db_path: str | Path | None = None,
) -> ModelFeatureResolution:
    """Resolve the model feature frame, preferring live features where valid.

    Precedence:
      1. An explicit panel path always wins, so backtests and reproductions stay
         pinned to a fixed file.
      2. US builds its fundamental contract from current snapshots and cached
         sector peers; India builds its technical contract from current adjusted
         prices and deterministic sector peers.
      3. A prepared panel is only a fail-closed fallback and still has to pass
         the configured freshness and point-in-time lineage gates.
    """
    resolution = ModelFeatureResolution()
    policy = load_model_safety_policy(market)

    # Artifact approval is evaluated before any network-backed live feature
    # work. This makes a known-invalid saved model fail closed and cheaply.
    if not policy.artifact_permitted:
        _apply_model_safety(
            resolution,
            None,
            market=market,
            as_of_date=as_of_date,
            policy=policy,
        )
        return resolution

    if explicit_panel:
        panel_path = Path(explicit_panel)
        frame = load_model_feature_frame(panel_path, tickers, as_of_date=as_of_date)
        resolution.source = "panel"
        resolution.panel_path = panel_path
        resolution.status = "loaded"
        resolution.diagnostics.append(f"data:model_feature_panel={panel_path} (explicit override)")
        _apply_model_safety(
            resolution,
            frame,
            market=market,
            as_of_date=as_of_date,
            policy=policy,
        )
        return resolution

    config = get_market_contract_config(market)
    ownership_store = None
    if ownership_db_path is not None and Path(ownership_db_path).expanduser().exists():
        ownership_store = OwnershipStore(ownership_db_path)
    if use_live_features and config.market == "INDIA":
        try:
            from investment_research.data.adapters.india_price_history import (
                IndiaPriceHistoryAdapter,
            )

            # Phase 4 makes India snapshot-derivable for fundamentals even
            # though its currently promoted contract is price-only. Use the
            # market-wide cache reader, which does not reject India based on
            # the old artifact's contract classification.
            peers = load_cached_market_snapshots(
                market=market,
                db_path=db_path,
                exclude_tickers=tickers,
                as_of_date=as_of_date,
            )
            universe = merge_snapshot_universe(snapshots, peers)
            price_adapter = IndiaPriceHistoryAdapter()
            known_by = _known_by_datetime(as_of_date)
            live = build_live_india_model_frame(
                universe,
                requested_tickers=tickers,
                as_of_date=as_of_date,
                ownership_store=ownership_store,
                price_history_loader=lambda ticker, start, end: price_adapter.history(
                    ticker,
                    start,
                    end,
                    known_by=known_by,
                ),
            )
            requested_set = set(tickers)
            resolution.price_frames = {
                ticker: frame
                for ticker, frame in live.price_frames.items()
                if ticker in requested_set
            }
            resolution.diagnostics.extend(f"data:{item}" for item in live.diagnostics)
            if live.is_scorable():
                resolution.source = "live"
                resolution.status = (
                    f"live:peers={live.peer_count},coverage={live.coverage.min_row_coverage:.2f}"
                )
                if _apply_model_safety(
                    resolution,
                    live.frame,
                    market=market,
                    as_of_date=as_of_date,
                    policy=policy,
                ):
                    return resolution
            resolution.status = (
                f"live_rejected:coverage={live.coverage.min_row_coverage:.2f}"
                f",peers={live.peer_count}"
            )
        except Exception as exc:
            resolution.status = f"live_error:{_compact_error(exc)}"
            resolution.diagnostics.append(
                f"data:live_india_model_features=error:{_compact_error(exc)}"
            )

    if use_live_features and config.snapshot_derivable:
        try:
            peers = load_cached_peer_snapshots(
                market=market,
                db_path=db_path,
                exclude_tickers=tickers,
                as_of_date=as_of_date,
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
                ownership_store=ownership_store,
            )
            requested_set = set(tickers)
            resolution.price_frames = {
                ticker: frame
                for ticker, frame in live.price_frames.items()
                if ticker in requested_set
            }
            resolution.diagnostics.extend(f"data:{item}" for item in live.diagnostics)

            if live.is_scorable():
                resolution.source = "live"
                resolution.status = (
                    f"live:peers={live.peer_count},coverage={live.coverage.min_row_coverage:.2f}"
                )
                if _apply_model_safety(
                    resolution,
                    live.frame,
                    market=market,
                    as_of_date=as_of_date,
                    policy=policy,
                ):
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
        frame = load_model_feature_frame(fallback_panel, tickers, as_of_date=as_of_date)
        resolution.source = "panel"
        resolution.panel_path = fallback_panel
        resolution.status = "panel_fallback" if resolution.status.startswith("live") else "loaded"
        resolution.diagnostics.append(
            f"data:model_feature_panel={fallback_panel} (prepared panel; not refreshed by this run)"
        )
        _apply_model_safety(
            resolution,
            frame,
            market=market,
            as_of_date=as_of_date,
            policy=policy,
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


def _save_pdf_report(
    final_state: dict[str, Any],
    *,
    report_dir: str | Path,
    run_id: str,
    diagnostics: list[str],
    report_audience: str = "retail",
    replay_mode: bool = False,
    cache_only: bool = False,
) -> Path | None:
    """Render the evidence-first PDF report; fall back gracefully if deps are missing."""

    from investment_research.orchestration.reports.pdf_report import (
        ReportDependencyError,
        render_pdf_report,
    )

    directory = Path(report_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_slug(run_id)}.pdf"

    if replay_mode or cache_only:
        def _price_fetcher(_symbol: str, _start: str, _end: str):
            return pd.DataFrame()
    else:
        price_service = MarketDataService()

        def _price_fetcher(symbol: str, start: str, end: str):
            return price_service.fetch_price_history(symbol, start, end)

    try:
        return render_pdf_report(
            final_state,
            path,
            price_fetcher=_price_fetcher,
            audience=report_audience,
        )
    except ReportDependencyError as exc:
        diagnostics.append(f"report:pdf=skipped ({_compact_error(exc)})")
    except Exception as exc:
        diagnostics.append(f"report:pdf=failed ({_compact_error(exc)})")
    return None


def load_ownership_overlays(
    tickers: list[str],
    *,
    as_of_date: str,
    db_path: str | Path = DEFAULT_OWNERSHIP_DB_PATH,
    screener_import_db_path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH,
    market: str = "US",
) -> tuple[dict[str, Any], dict[str, str]]:
    """Load filed ownership evidence without performing network retrieval in scoring."""

    store = OwnershipStore(db_path)
    overlays: dict[str, Any] = {}
    status: dict[str, str] = {}
    import_store = (
        ScreenerImportStore(screener_import_db_path)
        if Path(screener_import_db_path).exists()
        else None
    )
    for ticker in tickers:
        if str(market).strip().upper() == "INDIA":
            try:
                from investment_research.data.adapters.india_ownership import IndiaOwnershipAdapter

                repository_overlay = IndiaOwnershipAdapter().overlay(
                    ticker, known_by=_known_by_datetime(as_of_date)
                )
                if repository_overlay.has_evidence:
                    overlays[ticker] = repository_overlay
                    status[ticker] = "loaded:india_store"
                    continue
            except Exception:
                pass
        overlay = build_ownership_overlay(store, ticker, as_of_date)
        used_import = False
        if import_store is not None and overlay.latest_filing_date is None:
            imported = import_store.latest_shareholding(ticker, as_of_date)
            if imported is not None:
                overlay = apply_imported_shareholding(overlay, imported)
                used_import = overlay.latest_filing_date == imported.imported_at.date().isoformat()
        if overlay.has_evidence:
            overlays[ticker] = overlay
            source_prefix = "loaded:screener_import_fallback," if used_import else "loaded:"
            status[ticker] = (
                f"{source_prefix}snapshot={'yes' if overlay.latest_filing_date else 'no'},"
                f"bulk_block_30d={overlay.bulk_deal_count_30d},"
                f"insider_90d={overlay.insider_transaction_count_90d}"
            )
        else:
            status[ticker] = f"unavailable:no_filed_or_recent_evidence_by_{as_of_date}"
    return overlays, status


def refresh_india_ownership_data(
    tickers: list[str],
    *,
    as_of_date: str,
    db_path: str | Path = DEFAULT_OWNERSHIP_DB_PATH,
    fetcher: NseOwnershipFetcher | None = None,
    insider_lookback_days: int = 90,
) -> dict[str, str]:
    """Refresh official NSE ownership evidence before the scoring graph.

    Current exchange data must never be injected into a historical replay, so
    network retrieval is allowed only for today's decision date. Bulk/block
    deals and insider disclosures are fetched once market-wide; shareholding is
    fetched per company because that NSE endpoint is symbol-scoped.
    """

    if str(as_of_date)[:10] != date.today().isoformat():
        return {
            ticker: f"refresh_skipped:historical_as_of_{str(as_of_date)[:10]}"
            for ticker in tickers
        }
    if insider_lookback_days < 1:
        raise ValueError("insider_lookback_days must be positive")

    store = OwnershipStore(db_path)
    active_fetcher = fetcher or NseOwnershipFetcher(store=store)
    if active_fetcher.store is None:
        active_fetcher.store = store
    status_parts: dict[str, list[str]] = {ticker: [] for ticker in tickers}
    wanted = {ticker.upper(): ticker for ticker in tickers}

    try:
        deals = active_fetcher.fetch_deals()
        deal_counts = {ticker: 0 for ticker in tickers}
        for event in deals:
            requested = wanted.get(event.ticker.upper())
            if requested:
                deal_counts[requested] += 1
        for ticker in tickers:
            status_parts[ticker].append(f"nse_deals={deal_counts[ticker]}")
    except Exception as exc:
        error = _compact_error(exc)
        for ticker in tickers:
            status_parts[ticker].append(f"nse_deals_error={error}")

    insider_start = (
        datetime.fromisoformat(str(as_of_date)[:10]).date()
        - timedelta(days=insider_lookback_days)
    ).isoformat()
    try:
        insiders = active_fetcher.fetch_insider_trades(
            start=insider_start,
            end=str(as_of_date)[:10],
        )
        insider_counts = {ticker: 0 for ticker in tickers}
        for transaction in insiders:
            requested = wanted.get(transaction.ticker.upper())
            if requested:
                insider_counts[requested] += 1
        for ticker in tickers:
            status_parts[ticker].append(f"nse_insider={insider_counts[ticker]}")
    except Exception as exc:
        error = _compact_error(exc)
        for ticker in tickers:
            status_parts[ticker].append(f"nse_insider_error={error}")

    for ticker in tickers:
        try:
            snapshots = active_fetcher.fetch_shareholding(ticker=ticker)
            status_parts[ticker].append(f"nse_shareholding={len(snapshots)}")
        except Exception as exc:
            status_parts[ticker].append(
                f"nse_shareholding_error={_compact_error(exc)}"
            )
    return {
        ticker: "refresh:" + ",".join(parts)
        for ticker, parts in status_parts.items()
    }


def run_live_pipeline(
    tickers: Iterable[str] | str,
    *,
    market: str = "US",
    horizon: str = "long_term",
    as_of_date: str | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
    ownership_db_path: str | Path = DEFAULT_OWNERSHIP_DB_PATH,
    screener_import_db_path: str | Path = DEFAULT_SCREENER_IMPORT_DB_PATH,
    report_dir: str | Path = DEFAULT_REPORT_DIR,
    refresh_data: bool = False,
    allow_cache_fallback: bool = True,
    include_macro: bool = True,
    model_feature_panel: str | Path | None = None,
    use_live_model_features: bool = True,
    sentiment_lookback_days: int = 7,
    enable_llm_explanations: bool = False,
    ollama_model: str | None = None,
    save_report: bool = True,
    save_manifest_snapshot: bool = True,
    manifest_path: str | Path | None = None,
    replay_manifest: str | Path | None = None,
    strict_replay: bool = True,
    enable_label_stability: bool = True,
    label_history_db_path: str | Path | None = None,
    material_events: dict[str, str] | None = None,
    report_audience: str = "retail",
    enable_capital_returns: bool = False,
    enable_valuation: bool = False,
    enable_phase8_analysis: bool = False,
    india_coordinator: Any | None = None,
) -> LivePipelineResult:
    """Run ingestion, analysis, combination, and report generation."""

    pipeline_started = time.perf_counter()
    resolved_report_audience = normalize_report_audience(report_audience)

    if replay_manifest is not None:
        loaded_manifest = load_manifest(replay_manifest)
        replay_run_id = _make_run_id(list(loaded_manifest.bundle.tickers))
        graph_started = time.perf_counter()
        replay_state = state_from_manifest(loaded_manifest, run_id=replay_run_id)
        replay_state["enable_capital_returns"] = bool(enable_capital_returns)
        replay_state["enable_valuation"] = bool(enable_valuation)
        replay_state["enable_phase8_analysis"] = bool(enable_phase8_analysis)
        final_state = build_graph().invoke(replay_state)
        final_state = record_stage_duration(
            final_state,
            "graph_total",
            (time.perf_counter() - graph_started) * 1_000.0,
        )
        replay_digest = content_digest(canonical_scoring_payload(final_state))
        final_state["replay_scoring_digest"] = replay_digest
        if replay_digest != loaded_manifest.expected_scoring_digest:
            message = (
                "Replay scoring digest mismatch: "
                f"expected {loaded_manifest.expected_scoring_digest}, got {replay_digest}"
            )
            final_state.setdefault("diagnostics", []).append(f"replay:mismatch={message}")
            if strict_replay:
                raise RuntimeError(message)
        else:
            final_state.setdefault("diagnostics", []).append(
                f"replay:scoring_digest={replay_digest}"
            )
        source_status = dict(loaded_manifest.bundle.source_status)
        source_status["replay_manifest"] = str(
            Path(replay_manifest).expanduser().resolve()
        )
        source_status["manifest_digest"] = loaded_manifest.bundle_digest
        final_state["source_status"] = source_status
        final_state["manifest_path"] = str(
            Path(replay_manifest).expanduser().resolve()
        )
        final_state["report_audience"] = resolved_report_audience

        try:
            from investment_research.orchestration.reports.peer_review_report import render_report

            final_state["report_markdown"] = render_report(final_state)
        except Exception as exc:
            final_state.setdefault("diagnostics", []).append(
                f"report:markdown_rerender=skipped ({_compact_error(exc)})"
            )

        report_markdown = final_state.get("report_markdown", "")
        report_pdf_path: Path | None = None
        report_path: Path | None = None
        if save_report:
            pdf_started = time.perf_counter()
            report_pdf_path = _save_pdf_report(
                final_state,
                report_dir=report_dir,
                run_id=replay_run_id,
                diagnostics=final_state.setdefault("diagnostics", []),
                report_audience=resolved_report_audience,
                replay_mode=True,
            )
            final_state = record_stage_duration(
                final_state,
                "pdf_render",
                (time.perf_counter() - pdf_started) * 1_000.0,
            )
            report_path = (
                report_pdf_path
                if report_pdf_path is not None
                else _save_report(
                    report_markdown,
                    report_dir=report_dir,
                    run_id=replay_run_id,
                )
            )
        final_state["report_path"] = str(report_path) if report_path else None
        final_state["report_pdf_path"] = (
            str(report_pdf_path) if report_pdf_path else None
        )
        report_size = report_path.stat().st_size if report_path and report_path.exists() else None
        final_state = finalize_run_metrics(
            final_state,
            total_duration_ms=(time.perf_counter() - pipeline_started) * 1_000.0,
            source_status=source_status,
            report_size_bytes=report_size,
        )
        source_status["run_metrics"] = dict(final_state["run_metrics"])
        return LivePipelineResult(
            run_id=replay_run_id,
            final_state=final_state,
            report_markdown=report_markdown,
            report_path=report_path,
            report_pdf_path=report_pdf_path,
            manifest_path=Path(replay_manifest).expanduser().resolve(),
            source_status=source_status,
        )

    normalized_market = normalize_market(market)
    normalized_tickers = parse_tickers(tickers, market=normalized_market)
    if not normalized_tickers:
        raise ValueError("At least one ticker is required.")
    if not 1 <= sentiment_lookback_days <= 30:
        raise ValueError("sentiment_lookback_days must be between 1 and 30.")

    resolved_as_of = as_of_date or date.today().isoformat()
    # Current providers must never leak into a historical decision boundary,
    # even when a caller accidentally leaves refresh_data=True.
    runtime_refresh = bool(refresh_data and str(resolved_as_of)[:10] == date.today().isoformat())
    run_id = _make_run_id(normalized_tickers)

    india_coverage: IndiaCoverageReport | None = None
    if normalized_market == "INDIA":
        india_coverage = prepare_india_coverage(
            normalized_tickers,
            as_of_date=resolved_as_of,
            horizon=horizon,
            refresh=runtime_refresh,
            include_macro=include_macro,
            coordinator=india_coordinator,
        )

    snapshots, fundamental_status, initial_errors = load_fundamental_snapshots(
        normalized_tickers,
        market=normalized_market,
        db_path=db_path,
        refresh_data=runtime_refresh,
        allow_cache_fallback=allow_cache_fallback,
        screener_import_db_path=screener_import_db_path,
        as_of_date=resolved_as_of,
    )
    if not snapshots:
        raise RuntimeError("No fundamental snapshots were available for the selected tickers.")

    regime_data = load_regime_market_data(
        market=normalized_market,
        as_of_date=resolved_as_of,
        include_macro=include_macro,
        refresh_data=runtime_refresh,
        allow_cache_fallback=allow_cache_fallback,
    )

    ownership_refresh_status: dict[str, str] = {}
    if normalized_market == "INDIA" and runtime_refresh:
        ownership_refresh_status = refresh_india_ownership_data(
            normalized_tickers,
            as_of_date=resolved_as_of,
            db_path=ownership_db_path,
        )

    model_feature_started = time.perf_counter()
    model_features = resolve_model_feature_frame(
        snapshots=snapshots,
        tickers=normalized_tickers,
        market=normalized_market,
        as_of_date=resolved_as_of,
        db_path=db_path,
        explicit_panel=model_feature_panel,
        use_live_features=use_live_model_features,
        include_regime_features=include_macro,
        ownership_db_path=ownership_db_path,
    )
    model_feature_duration_ms = (time.perf_counter() - model_feature_started) * 1_000.0
    model_feature_frame = model_features.frame
    fundamental_peers = load_cached_market_snapshots(
        market=normalized_market,
        db_path=db_path,
        exclude_tickers=normalized_tickers,
        as_of_date=resolved_as_of,
    )
    ownership_overlays, ownership_status = load_ownership_overlays(
        normalized_tickers,
        as_of_date=resolved_as_of,
        db_path=ownership_db_path,
        screener_import_db_path=screener_import_db_path,
        market=normalized_market,
    )
    for ticker, refresh_status in ownership_refresh_status.items():
        loaded_status = ownership_status.get(ticker, "unavailable")
        ownership_status[ticker] = f"{refresh_status}|{loaded_status}"

    company_profiles: dict[str, dict[str, Any]] = {}
    benchmark_price_frame: pd.DataFrame | None = None
    report_evidence_diagnostics: list[str] = []
    if normalized_market == "INDIA":
        try:
            from investment_research.orchestration.reports.report_evidence import (
                load_india_report_evidence,
            )

            report_evidence = load_india_report_evidence(
                normalized_tickers,
                as_of_date=resolved_as_of,
            )
            company_profiles = report_evidence.company_profiles
            benchmark_price_frame = report_evidence.benchmark_price_frame
            # These six-year PIT frames are the single source for report facts
            # and charts. They also supersede the shorter model-feature slice
            # for requested tickers without causing provider I/O.
            model_features.price_frames.update(report_evidence.price_frames)
            report_evidence_diagnostics.extend(report_evidence.diagnostics)
        except Exception as exc:
            report_evidence_diagnostics.append(
                f"report_evidence=unavailable:{_compact_error(exc)}"
            )

    diagnostics = [f"data:fundamental:{ticker}={status}" for ticker, status in sorted(fundamental_status.items())]
    diagnostics.extend(f"data:regime:{source}={status}" for source, status in sorted(regime_data.source_status.items()))
    diagnostics.extend(model_features.diagnostics)
    diagnostics.extend(
        f"data:ownership:{ticker}={status}" for ticker, status in sorted(ownership_status.items())
    )
    diagnostics.extend(f"data:{item}" for item in report_evidence_diagnostics)
    label_policy_store = None
    if enable_label_stability:
        label_policy_store = (
            LabelPolicyStore(label_history_db_path)
            if label_history_db_path is not None
            else LabelPolicyStore()
        )

    text_corpus_stream: dict[str, list[Any]] = {}
    ingestion_feeder = None
    if normalized_market == "INDIA":
        # Indian provider I/O belongs to the pre-graph coordinator. The graph
        # receives only normalized, PIT-filtered repository evidence.
        from investment_research.data.adapters.india_evidence import IndiaStoredEvidenceFeeder
        from investment_research.xmaf.connectors.aggregator import UnifiedDataFeeder

        ingestion_feeder = UnifiedDataFeeder(feeders=[IndiaStoredEvidenceFeeder()])
    elif not runtime_refresh:
        # Existing US cache formats do not yet expose a repository-only feeder;
        # an explicit empty corpus is safer than silently calling current APIs.
        text_corpus_stream = {ticker: [] for ticker in normalized_tickers}

    state = {
        "run_id": run_id,
        "as_of_date": resolved_as_of,
        "horizon": horizon,
        "market": normalized_market,
        "tickers": normalized_tickers,
        "fundamental_snapshots": snapshots,
        "fundamental_peer_snapshots": fundamental_peers,
        "model_feature_frame": model_feature_frame,
        "sentiment_lookback_days": sentiment_lookback_days,
        "text_corpus_stream": text_corpus_stream,
        "ingestion_feeder": ingestion_feeder,
        "refresh_data": runtime_refresh,
        "ownership_overlays": ownership_overlays,
        "ownership_status": ownership_status,
        "regime_price_frame": regime_data.price_frame,
        "regime_vix_frame": regime_data.vix_frame,
        "regime_macro_frame": regime_data.macro_frame,
        "price_frames": model_features.price_frames,
        "benchmark_price_frame": benchmark_price_frame,
        "company_profiles": company_profiles,
        "enable_capital_returns": bool(enable_capital_returns),
        "enable_valuation": bool(enable_valuation),
        "enable_phase8_analysis": bool(enable_phase8_analysis),
        "enable_combiner_llm_explanations": enable_llm_explanations,
        "combiner_ollama_model": ollama_model or "",
        "enable_label_stability": enable_label_stability,
        "label_policy_store": label_policy_store,
        "material_events": dict(material_events or {}),
        "recommendation_evidence_context": {
            "model_available": model_feature_frame is not None,
            "model_status": model_features.status,
            "india_coverage": india_coverage.as_dict() if india_coverage is not None else {},
        },
        "diagnostics": diagnostics,
        "errors": initial_errors,
    }
    state = record_stage_duration(state, "model_features", model_feature_duration_ms)

    graph_started = time.perf_counter()
    final_state = build_graph().invoke(state)
    final_state = record_stage_duration(
        final_state,
        "graph_total",
        (time.perf_counter() - graph_started) * 1_000.0,
    )
    diagnostics = final_state.setdefault("diagnostics", [])
    source_status = {
        "market": normalized_market,
        "fundamentals": fundamental_status,
        "sentiment": final_state.get("ingestion_status", {}),
        "ownership": ownership_status,
        "screener_import": (
            ScreenerImportStore(screener_import_db_path).status()
            if Path(screener_import_db_path).exists()
            else {"source": "authorized_operator_files", "status": "not_imported"}
        ),
        "regime": regime_data.source_status,
        "model_feature_panel": (
            str(model_features.panel_path) if model_features.panel_path is not None else None
        ),
        "model_feature_panel_status": model_features.status,
        "model_feature_source": model_features.source,
        "model_feature_safety": (
            model_features.safety.to_dict() if model_features.safety is not None else None
        ),
        "india_ingestion": india_coverage.as_dict() if india_coverage is not None else None,
    }
    final_state["source_status"] = source_status
    final_state["report_audience"] = resolved_report_audience

    # Recent-developments digest: read the accumulated EXA news store (no API cost)
    # so the report can present richer company context than sentiment scoring uses.
    try:
        from investment_research.orchestration.reports.news_digest import build_news_digest

        final_state["news_digest"] = build_news_digest(
            normalized_tickers,
            as_of_date=resolved_as_of,
            store=final_state.get("news_store"),
        )
    except Exception as exc:
        final_state["news_digest"] = {}
        diagnostics.append(f"report:news_digest=skipped ({_compact_error(exc)})")

    saved_manifest_path: Path | None = None
    if save_manifest_snapshot:
        manifest_started = time.perf_counter()
        try:
            manifest = build_manifest(final_state, source_status=source_status)
            saved_manifest_path = save_manifest(manifest, manifest_path)
            final_state["manifest_digest"] = manifest.bundle_digest
            final_state["manifest_path"] = str(saved_manifest_path)
            source_status["manifest_path"] = str(saved_manifest_path)
            source_status["manifest_digest"] = manifest.bundle_digest
            final_state = record_stage_duration(
                final_state,
                "manifest",
                (time.perf_counter() - manifest_started) * 1_000.0,
            )
        except Exception as exc:
            diagnostics.append(f"manifest:save=failed ({_compact_error(exc)})")
            raise

    # Re-render only after the digest, source status, and manifest are attached.
    try:
        from investment_research.orchestration.reports.peer_review_report import render_report

        final_state["report_markdown"] = render_report(final_state)
    except Exception as exc:
        diagnostics.append(f"report:markdown_rerender=skipped ({_compact_error(exc)})")

    report_markdown = final_state.get("report_markdown", "")
    report_pdf_path: Path | None = None
    report_path: Path | None = None
    if save_report:
        pdf_started = time.perf_counter()
        report_pdf_path = _save_pdf_report(
            final_state,
            report_dir=report_dir,
            run_id=run_id,
            diagnostics=diagnostics,
            report_audience=resolved_report_audience,
            cache_only=not runtime_refresh,
        )
        final_state = record_stage_duration(
            final_state,
            "pdf_render",
            (time.perf_counter() - pdf_started) * 1_000.0,
        )
        if report_pdf_path is not None:
            report_path = report_pdf_path
        else:
            # Fallback so a report file always exists even without PDF dependencies.
            report_path = _save_report(report_markdown, report_dir=report_dir, run_id=run_id)
    final_state["report_path"] = str(report_path) if report_path else None
    final_state["report_pdf_path"] = str(report_pdf_path) if report_pdf_path else None
    report_size = report_path.stat().st_size if report_path and report_path.exists() else None
    final_state = finalize_run_metrics(
        final_state,
        total_duration_ms=(time.perf_counter() - pipeline_started) * 1_000.0,
        source_status=source_status,
        report_size_bytes=report_size,
    )
    source_status["run_metrics"] = dict(final_state["run_metrics"])

    return LivePipelineResult(
        run_id=run_id,
        final_state=final_state,
        report_markdown=report_markdown,
        report_path=report_path,
        report_pdf_path=report_pdf_path,
        manifest_path=saved_manifest_path,
        source_status=source_status,
    )
