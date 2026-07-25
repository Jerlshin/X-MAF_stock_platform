"""Rule-based regime classifier engine."""

from __future__ import annotations

from datetime import date
from typing import Any

from investment_research.orchestration.regime.feature_builder import build_regime_features
from investment_research.orchestration.regime.rules import (
    classify_equity_trend,
    classify_macro_growth,
    classify_overall,
    classify_rates,
    classify_volatility,
)
from investment_research.orchestration.regime.schemas import RegimeFeatures, RegimeNodeOutput


def _model_dump(model: RegimeFeatures) -> dict[str, float | None]:
    if hasattr(model, "model_dump"):
        return model.model_dump()
    return model.dict()


def _subregime_coverage(*regimes: str) -> float:
    if not regimes:
        return 0.0
    return sum(1 for regime in regimes if regime != "UNKNOWN") / len(regimes)


class RegimeClassifierEngine:
    """Transparent rule-based market regime classifier."""

    def run(
        self,
        as_of_date: str | date | None = None,
        market: str = "US",
        benchmark_symbol: str = "SPY",
        vix_symbol: str = "^VIX",
        features: RegimeFeatures | None = None,
        price_frame: Any | None = None,
        vix_frame: Any | None = None,
        macro_frame: Any | None = None,
        fetch_live: bool = False,
    ) -> RegimeNodeOutput:
        diagnostics = [f"regime_engine: market={market}"]
        active_features = features or build_regime_features(
            as_of_date=as_of_date,
            benchmark_symbol=benchmark_symbol,
            vix_symbol=vix_symbol,
            price_frame=price_frame,
            vix_frame=vix_frame,
            macro_frame=macro_frame,
            fetch_live=fetch_live,
        )

        equity = classify_equity_trend(active_features)
        volatility = classify_volatility(active_features)
        rates = classify_rates(active_features)
        macro = classify_macro_growth(active_features)
        overall = classify_overall(equity.regime, volatility.regime)

        drivers = [
            *equity.drivers,
            *volatility.drivers,
            *rates.drivers,
            *macro.drivers,
            *overall.drivers,
        ]
        diagnostics.extend(
            [
                *equity.diagnostics,
                *volatility.diagnostics,
                *rates.diagnostics,
                *macro.diagnostics,
                *overall.diagnostics,
            ]
        )

        coverage = _subregime_coverage(
            equity.regime,
            volatility.regime,
            rates.regime,
            macro.regime,
        )
        return RegimeNodeOutput(
            equity_trend_regime=equity.regime,
            volatility_regime=volatility.regime,
            rate_regime=rates.regime,
            macro_growth_regime=macro.regime,
            overall_regime=overall.regime,
            subregime_coverage=coverage,
            confidence=coverage,
            drivers=drivers,
            features_used=_model_dump(active_features),
            diagnostics=diagnostics,
        )
