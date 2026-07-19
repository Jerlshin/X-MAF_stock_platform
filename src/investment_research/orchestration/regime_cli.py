"""Live inspection runner for the orchestrator regime classifier.

This script uses the production RegimeClassifierEngine path. By default it
fetches live SPY/VIX data through yfinance. Use --include-macro to also fetch
FRED DGS10, DGS2, and FEDFUNDS data, or --offline-fixture for a no-network
sanity check.

Run:
    venv/bin/python test_live_regime_classifier.py
    venv/bin/python test_live_regime_classifier.py --include-macro
    venv/bin/python test_live_regime_classifier.py --offline-fixture
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from typing import Any

import numpy as np
import pandas as pd

from investment_research.orchestration.regime.engine import RegimeClassifierEngine
from investment_research.orchestration.regime.schemas import RegimeNodeOutput
from investment_research.data.fundamental.market_data import MarketDataService


def _model_dump(output: RegimeNodeOutput) -> dict[str, Any]:
    if hasattr(output, "model_dump"):
        return output.model_dump()
    return output.dict()


def _format_value(value: Any) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return str(value)


def _make_price_frame(close_values: np.ndarray) -> pd.DataFrame:
    index = pd.date_range("2025-01-02", periods=len(close_values), freq="B")
    close = pd.Series(close_values, index=index)
    return pd.DataFrame({"High": close + 1.0, "Low": close - 1.0, "Close": close}, index=index)


def _make_offline_fixture_frames() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Build deterministic frames that exercise the real feature/rule path."""

    price_frame = _make_price_frame(np.linspace(100.0, 128.0, 220))
    vix_frame = pd.DataFrame(
        {"Close": np.linspace(14.0, 18.0, 220)},
        index=price_frame.index,
    )
    macro_dates = pd.date_range("2025-01-31", periods=9, freq="ME")
    macro_frame = pd.DataFrame(
        {
            "DGS10": [4.2, 4.1, 4.0, 3.9, 3.9, 3.8, 3.7, 3.7, 3.6],
            "DGS2": [4.5, 4.5, 4.4, 4.3, 4.3, 4.2, 4.1, 4.0, 3.9],
            "FEDFUNDS": [5.0, 5.0, 5.0, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6],
        },
        index=macro_dates,
    )
    return price_frame, vix_frame, macro_frame


def run_regime_check(
    *,
    as_of_date: str | None = None,
    benchmark_symbol: str = "SPY",
    vix_symbol: str = "^VIX",
    include_macro: bool = False,
    offline_fixture: bool = False,
    market_data_service: MarketDataService | None = None,
) -> RegimeNodeOutput:
    """Run the real regime engine using live data or deterministic frames."""

    engine = RegimeClassifierEngine()
    if offline_fixture:
        price_frame, vix_frame, macro_frame = _make_offline_fixture_frames()
        return engine.run(
            as_of_date=as_of_date,
            price_frame=price_frame,
            vix_frame=vix_frame,
            macro_frame=macro_frame if include_macro else None,
            fetch_live=False,
        )

    service = market_data_service or MarketDataService()
    market_data = service.get_regime_inputs(
        as_of_date=as_of_date,
        benchmark_symbol=benchmark_symbol,
        vix_symbol=vix_symbol,
        include_macro=include_macro,
    )
    output = engine.run(
        as_of_date=as_of_date,
        market="US",
        price_frame=market_data.price_frame,
        vix_frame=market_data.vix_frame,
        macro_frame=market_data.macro_frame,
        fetch_live=False,
    )
    output.diagnostics.extend(
        f"market_data:{source}={status}"
        for source, status in sorted(market_data.source_status.items())
    )
    return output


def render_output(output: RegimeNodeOutput, *, as_of_date: str | None, include_macro: bool) -> str:
    """Render a compact CLI-friendly regime report."""

    lines = [
        "=== Live Regime Classifier ===",
        f"As of date: {as_of_date or date.today().isoformat()}",
        f"Macro included: {'yes' if include_macro else 'no'}",
        "",
        "Regimes:",
        f"- Overall: {output.overall_regime}",
        f"- Equity trend: {output.equity_trend_regime}",
        f"- Volatility: {output.volatility_regime}",
        f"- Rates: {output.rate_regime}",
        f"- Macro growth: {output.macro_growth_regime}",
        f"- Confidence: {output.confidence:.2f}",
        "",
        "Drivers:",
    ]
    lines.extend(f"- {driver}" for driver in output.drivers) if output.drivers else lines.append("- None")

    lines.extend(["", "Features:"])
    if output.features_used:
        for name, value in output.features_used.items():
            lines.append(f"- {name}: {_format_value(value)}")
    else:
        lines.append("- None")

    lines.extend(["", "Diagnostics:"])
    lines.extend(f"- {item}" for item in output.diagnostics) if output.diagnostics else lines.append("- None")
    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the real market regime classifier for inspection.")
    parser.add_argument("--as-of-date", default=None, help="Optional YYYY-MM-DD cutoff date for feature selection.")
    parser.add_argument("--benchmark-symbol", default="SPY", help="Equity benchmark symbol. Default: SPY.")
    parser.add_argument("--vix-symbol", default="^VIX", help="Volatility index symbol. Default: ^VIX.")
    parser.add_argument("--include-macro", action="store_true", help="Fetch FRED macro series and include rates/yield curve.")
    parser.add_argument("--offline-fixture", action="store_true", help="Use deterministic in-memory frames; no network calls.")
    parser.add_argument("--json", action="store_true", help="Print raw RegimeNodeOutput as JSON.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output = run_regime_check(
        as_of_date=args.as_of_date,
        benchmark_symbol=args.benchmark_symbol,
        vix_symbol=args.vix_symbol,
        include_macro=args.include_macro,
        offline_fixture=args.offline_fixture,
    )
    if args.json:
        print(json.dumps(_model_dump(output), indent=2, sort_keys=True))
        return
    print(render_output(output, as_of_date=args.as_of_date, include_macro=args.include_macro))


if __name__ == "__main__":
    main()
