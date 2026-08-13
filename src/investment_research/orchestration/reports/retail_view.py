"""Deterministic adapter from orchestrator state to plain retail report data."""

from __future__ import annotations

import html
import math
import re
from typing import Any
from urllib.parse import urlparse

import pandas as pd

from investment_research.orchestration.reports.health_bands import assess_metric_health
from investment_research.orchestration.reports.capital_returns import calculate_capital_returns
from investment_research.orchestration.reports.valuation import calculate_valuation
from investment_research.orchestration.reports.long_term_analysis import calculate_long_term_analysis
from investment_research.orchestration.reports.terminology import (
    CONFIDENCE_LABELS,
    CONTRIBUTION_LABELS,
    REGIME_LABELS,
    SYSTEM_VIEW_LABELS,
    TERMS,
    format_metric_value,
    metric_key,
    term_for,
)
from investment_research.orchestration.reports.view_models import (
    BusinessProfileView,
    CAPITAL_RETURNS_REPORT_VIEW_VERSION,
    LONG_TERM_REPORT_VIEW_VERSION,
    CalloutView,
    FinancialTrendRowView,
    FinancialTrendsView,
    MetricView,
    PriceFactsView,
    RecentDevelopmentView,
    RevenueMixRowView,
    RetailRunView,
    RetailStockView,
    ScoreStepView,
    SourceLinkView,
    UnavailableStockView,
    VALUATION_REPORT_VIEW_VERSION,
)


def _field(payload: Any, name: str, default: Any = None) -> Any:
    if payload is None:
        return default
    if isinstance(payload, dict):
        return payload.get(name, default)
    return getattr(payload, name, default)


def _number(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _normalized_price_series(frame: Any) -> tuple[pd.Series | None, str, str, str]:
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return None, "unavailable", "Return unavailable", ""
    working = frame.copy()
    index = pd.to_datetime(working.index, errors="coerce", utc=True)
    valid_index = ~index.isna()
    working = working.loc[valid_index]
    index = index[valid_index]
    if working.empty:
        return None, "unavailable", "Return unavailable", ""
    working.index = index.tz_convert(None)
    columns = {str(column).strip().lower().replace("_", " "): column for column in working.columns}
    adjusted_column = columns.get("adj close") or columns.get("adjusted close")
    close_column = columns.get("close")
    adjusted = (
        pd.to_numeric(working[adjusted_column], errors="coerce")
        if adjusted_column is not None
        else None
    )
    close = (
        pd.to_numeric(working[close_column], errors="coerce")
        if close_column is not None
        else None
    )
    if adjusted is not None and adjusted.notna().all() and len(adjusted) == len(working):
        series = adjusted
        basis = "adjusted_close"
        return_kind = "Adjusted-price return"
    elif close is not None:
        series = close.dropna()
        basis = "raw_close"
        return_kind = "Price return (dividends and corporate-action adjustments may be excluded)"
    else:
        return None, "unavailable", "Return unavailable", ""
    series = series[~series.index.duplicated(keep="last")].sort_index()
    source = str(frame.attrs.get("price_source") or "stored point-in-time price history")
    return (series if not series.empty else None), basis, return_kind, source


def _period_return(series: pd.Series | None, years: int) -> float | None:
    if series is None or series.empty:
        return None
    end_date = series.index[-1]
    target = end_date - pd.DateOffset(years=years)
    candidates = series.loc[series.index <= target]
    if candidates.empty or (target - candidates.index[-1]).days > 14:
        return None
    start_value = _number(candidates.iloc[-1])
    end_value = _number(series.iloc[-1])
    if start_value is None or end_value is None or start_value <= 0:
        return None
    return end_value / start_value - 1.0


def _price_facts(state: dict[str, Any], ticker: str, snapshot: Any) -> PriceFactsView:
    frame = (state.get("price_frames", {}) or {}).get(ticker)
    series, basis, return_kind, source = _normalized_price_series(frame)
    benchmark, _benchmark_basis, _benchmark_kind, benchmark_source = _normalized_price_series(
        state.get("benchmark_price_frame")
    )
    derived = dict(_field(snapshot, "derived_metrics", {}) or {})
    market_cap = _number(derived.get("market_cap"))
    if series is None:
        status = "partial" if market_cap is not None else "unavailable"
        return PriceFactsView(
            market_cap=market_cap,
            availability_status=status,  # type: ignore[arg-type]
            note="Stored price history was unavailable; no price-performance claim was made.",
        )

    last_price = _number(series.iloc[-1])
    last_date = series.index[-1]
    one_year = series.loc[series.index >= last_date - pd.Timedelta(days=366)]
    five_year = series.loc[series.index >= last_date - pd.DateOffset(years=5)]
    returns = {years: _period_return(series, years) for years in (1, 3, 5)}
    benchmark_returns = {years: _period_return(benchmark, years) for years in (1, 3, 5)}
    excess = {
        years: (
            returns[years] - benchmark_returns[years]
            if returns[years] is not None and benchmark_returns[years] is not None
            else None
        )
        for years in (1, 3, 5)
    }
    five_year_high = _number(five_year.max()) if not five_year.empty else None
    drawdown = (
        last_price / five_year_high - 1.0
        if last_price is not None and five_year_high is not None and five_year_high > 0
        else None
    )
    complete = all(returns[years] is not None for years in (1, 3, 5)) and all(
        benchmark_returns[years] is not None for years in (1, 3, 5)
    )
    missing_benchmark = [
        f"{years}y" for years in (1, 3, 5) if benchmark_returns[years] is None
    ]
    note = ""
    if missing_benchmark:
        note = (
            "Nifty 50 comparison unavailable for "
            + ", ".join(missing_benchmark)
            + " because the PIT benchmark store does not cover those full horizons."
        )
    return PriceFactsView(
        last_price=last_price,
        market_cap=market_cap,
        fifty_two_week_low=_number(one_year.min()) if not one_year.empty else None,
        fifty_two_week_high=_number(one_year.max()) if not one_year.empty else None,
        return_1y=returns[1],
        return_3y=returns[3],
        return_5y=returns[5],
        benchmark_return_1y=benchmark_returns[1],
        benchmark_return_3y=benchmark_returns[3],
        benchmark_return_5y=benchmark_returns[5],
        excess_return_1y=excess[1],
        excess_return_3y=excess[3],
        excess_return_5y=excess[5],
        drawdown_from_five_year_high=drawdown,
        price_basis=basis,  # type: ignore[arg-type]
        return_kind=return_kind,
        as_of_date=last_date.date().isoformat(),
        source=source,
        benchmark_source=benchmark_source,
        availability_status="available" if complete else "partial",
        note=note,
    )


def _revenue_mix(profile: dict[str, Any], *, source: str, period: str) -> list[RevenueMixRowView]:
    raw = next(
        (
            profile.get(key)
            for key in ("revenueMix", "revenue_mix", "segmentRevenue", "segments")
            if profile.get(key)
        ),
        None,
    )
    candidates: list[tuple[str, Any]] = []
    if isinstance(raw, dict):
        candidates = [(str(key), value) for key, value in raw.items()]
    elif isinstance(raw, list):
        for index, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            name = item.get("segment") or item.get("name") or item.get("label") or f"Segment {index + 1}"
            candidates.append((str(name), item))
    rows: list[RevenueMixRowView] = []
    for name, payload in candidates:
        if isinstance(payload, dict):
            revenue = _number(payload.get("revenue") or payload.get("value"))
            share = _number(payload.get("share") or payload.get("percentage") or payload.get("percent"))
            row_period = str(payload.get("period") or period)
            row_source = str(payload.get("source") or source)
        else:
            revenue = _number(payload)
            share = None
            row_period = period
            row_source = source
        if revenue is None and share is None:
            continue
        if share is not None and share > 1.0:
            share /= 100.0
        rows.append(
            RevenueMixRowView(
                segment=name,
                revenue=revenue,
                share=share,
                period=row_period,
                source=row_source,
            )
        )
    return rows


def _business_profile(state: dict[str, Any], ticker: str) -> BusinessProfileView:
    payload = dict((state.get("company_profiles", {}) or {}).get(ticker) or {})
    profile = dict(payload.get("profile") or {})
    source = str(payload.get("source") or "")
    period = str(payload.get("observed_at") or "")[:10]
    description = " ".join(
        str(
            profile.get("companyDescription")
            or profile.get("longBusinessSummary")
            or profile.get("description")
            or ""
        ).split()
    )
    mix = _revenue_mix(profile, source=source, period=period)
    if not description and not mix:
        return BusinessProfileView()
    return BusinessProfileView(
        description=description or "Business description not available from the stored sources.",
        description_source=source,
        description_period=period,
        revenue_mix=mix,
        availability_status="available" if description and mix else "partial",
        revenue_mix_note=(
            ""
            if mix
            else "Segment names may appear in the sourced description, but a numeric revenue mix was not available."
        ),
    )


def _series_map(derived: dict[str, Any], key: str) -> dict[str, float | None]:
    raw = derived.get(key)
    if not isinstance(raw, dict):
        return {}
    return {str(period)[:10]: _number(value) for period, value in raw.items()}


def _ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None or denominator == 0:
        return None
    return numerator / denominator


def _financial_trends(snapshot: Any) -> FinancialTrendsView:
    derived = dict(_field(snapshot, "derived_metrics", {}) or {})
    series = {
        key: _series_map(derived, key)
        for key in (
            "annual_revenue",
            "annual_operating_income",
            "annual_ebitda",
            "annual_net_income",
            "annual_free_cash_flow",
            "annual_total_debt",
            "annual_equity",
        )
    }
    periods = sorted({period for values in series.values() for period in values})[-10:]
    if not periods:
        return FinancialTrendsView(
            currency=str(_field(snapshot, "currency", "") or ""),
            note="No annual trend series were available; gaps were not interpolated.",
        )
    rows: list[FinancialTrendRowView] = []
    gaps = 0
    for period in periods:
        revenue = series["annual_revenue"].get(period)
        equity = series["annual_equity"].get(period)
        net_income = series["annual_net_income"].get(period)
        values = {
            "revenue": revenue,
            "operating_margin": _ratio(series["annual_operating_income"].get(period), revenue),
            "ebitda_margin": _ratio(series["annual_ebitda"].get(period), revenue),
            "net_income": net_income,
            "free_cash_flow": series["annual_free_cash_flow"].get(period),
            "debt_to_equity": _ratio(series["annual_total_debt"].get(period), equity),
            "roe": _ratio(net_income, equity),
        }
        gaps += sum(value is None for value in values.values())
        rows.append(FinancialTrendRowView(period=period, **values))
    provenance = dict(_field(snapshot, "field_provenance", {}) or {}).get("annual_revenue", {})
    source = str(_field(provenance, "source", "") or _field(snapshot, "source_version", ""))
    return FinancialTrendsView(
        rows=rows,
        currency=str(_field(snapshot, "currency", "") or ""),
        source=source,
        availability_status="available" if gaps == 0 else "partial",
        note=(
            "Annual values are shown in reported currency units; missing cells are preserved."
            if gaps
            else "Annual values are shown in reported currency units."
        ),
    )


def _recent_developments(state: dict[str, Any], ticker: str) -> list[RecentDevelopmentView]:
    digest = (state.get("news_digest", {}) or {}).get(ticker)
    rows: list[RecentDevelopmentView] = []
    for item in list(_field(digest, "items", []) or []):
        headline = " ".join(str(_field(item, "headline", "") or "").split())
        summary = " ".join(str(_field(item, "excerpt", "") or "").split())
        source = str(_field(item, "source", "") or "")
        if not headline or not summary or not source:
            continue
        rows.append(
            RecentDevelopmentView(
                category=str(_field(item, "category_label", "Recent development") or "Recent development"),
                headline=headline,
                summary=summary,
                source=source,
                published=str(_field(item, "published_date", "") or ""),
                url=_http_url(_field(item, "url", "")),
            )
        )
        if len(rows) == 6:
            break
    return rows


def _plain_label(value: Any) -> str:
    text = str(value or "UNKNOWN").upper()
    return SYSTEM_VIEW_LABELS.get(text, text.replace("_", " ").title())


def _confidence_label(value: Any) -> str:
    normalized = str(value or "low").strip().lower()
    return CONFIDENCE_LABELS.get(normalized, normalized.title() or "Limited confidence")


def _confidence_adjective(value: Any) -> str:
    """The label without its trailing noun, for use inside a sentence.

    ``_confidence_label`` yields "High confidence", which reads as "confidence
    is high confidence" when embedded. This returns just "high".
    """

    label = _confidence_label(value).lower()
    if ":" in label:
        return label.rsplit(":", 1)[1].strip()
    for suffix in (" confidence", " certainty"):
        if label.endswith(suffix):
            return label[: -len(suffix)].strip() or label
    return label


def _horizon_label(value: Any) -> str:
    return {
        "long_term": "Long term",
        "short_term": "Short term",
        "intraday": "Intraday",
    }.get(str(value or ""), str(value or "Not specified").replace("_", " ").title())


def _clean_sentence(value: Any) -> str:
    text = html.unescape(str(value or ""))
    replacements = {
        "RISK_OFF": "a cautious market",
        "RISK_ON": "a supportive market",
        "HIGH_VOL": "wider price swings",
        "NORMAL_VOL": "usual price swings",
        "LOW_VOL": "calmer price swings",
        "deterministic-only": "rule-based method only",
        "peer universe": "comparison group",
        "fundamentals": "company financial results",
    }
    for source, replacement in replacements.items():
        text = text.replace(source, replacement)
    text = re.sub(r"\b[a-z][a-z0-9_]*=[^\s,;]+", "", text)
    text = re.sub(r"\s+", " ", text).strip(" -:;,.")
    if not text:
        return ""
    return text[0].upper() + text[1:]


def _limiting_factor(assessment: Any) -> str | None:
    """Name the biggest gap in the evidence, or ``None`` if none is identifiable.

    Returning ``None`` matters: the previous fallback string produced sentences
    like "The main limitation is that the available evidence has limits", which
    restates the confidence label instead of explaining it. Callers omit the
    clause entirely rather than print a tautology.
    """

    limiting = list(_field(assessment, "limiting_factors", []) or [])
    if not limiting:
        components = list(_field(assessment, "components", []) or [])
        losses = []
        for component in components:
            weight = _number(_field(component, "weight")) or 0.0
            score = _number(_field(component, "score")) or 0.0
            if str(_field(component, "kind", "weighted")) != "weighted":
                continue
            losses.append((weight * (1.0 - score), component))
        if losses:
            _loss, component = max(losses, key=lambda item: item[0])
            label = str(_field(component, "label", "") or "")
            limiting = [f"{label}: {_field(component, 'status', '')}"]
    if not limiting:
        evidence = _number(_field(assessment, "evidence_sufficiency"))
        agreement = _number(_field(assessment, "signal_agreement"))
        if agreement is not None and agreement < 0.40:
            return "the financial, news and market signals do not agree"
        if evidence is not None and evidence < 0.60:
            return "some important evidence is missing or weak"
        return None
    raw = str(limiting[0])
    label, _, status = raw.partition(":")
    label_map = {
        "Fundamental data quality": "the company data is incomplete",
        "Statement freshness": "the financial statements are not recent enough",
        "Peer universe quality": "the comparison group is broad or small",
        "Sentiment evidence": "there is limited recent news evidence",
        "Model availability": "the ranking model was unavailable",
        "Regime coverage": "the wider market picture is incomplete",
    }
    base = label_map.get(label.strip(), _clean_sentence(label))
    if status.strip().lower() in {"unknown", "unavailable"}:
        return base
    return base


def _unavailable_reason(
    state: dict[str, Any],
    ticker: str,
    output: Any,
    snapshot: Any,
) -> tuple[str, str]:
    """Explain, in plain language, why a requested ticker has no score.

    Returns ``(reason, detail)`` - the reason is safe for a retail reader, the
    detail carries the raw status or error text for the analyst appendix.
    """

    errors = state.get("errors", {}) or {}
    raw_errors = [str(item) for item in (errors.get(ticker) or []) if str(item).strip()]
    status_map = (state.get("source_status", {}) or {}).get("fundamentals", {}) or {}
    raw_status = str(status_map.get(ticker, "") or "")
    detail = "; ".join([part for part in (raw_status, *raw_errors) if part])

    joined = " ".join(raw_errors).lower()
    status_lower = raw_status.lower()
    eligibility = str(_field(snapshot, "eligibility_status", "") or "").upper()
    eligibility_reasons = [
        str(item)
        for item in list(_field(snapshot, "eligibility_reasons", []) or [])
        if str(item).strip()
    ]
    if not detail and eligibility:
        detail = f"eligibility: {eligibility}"
        if eligibility_reasons:
            detail += " - " + "; ".join(eligibility_reasons)

    if (
        "eligibility" in joined
        or "incomplete" in joined
        or "incomplete" in status_lower
        or eligibility == "INCOMPLETE"
    ):
        reason = (
            "Its published financials were too incomplete to score fairly, "
            "so no score was produced."
        )
    elif "fetch_error" in status_lower or "fetch failed" in joined:
        reason = (
            "The financial data for this company could not be retrieved on this run, "
            "so no score was produced."
        )
    elif "no usable fundamental snapshot" in joined or not raw_status:
        reason = (
            "No usable financial statements were available for this company, "
            "so no score was produced."
        )
    else:
        reason = "This company could not be scored on this run."

    if snapshot is None and output is None:
        reason += " Nothing below should be read as a view on the company."
    return reason, detail


def _market_summary(regime: Any) -> tuple[str, str]:
    overall = str(_field(regime, "overall_regime", "UNKNOWN") or "UNKNOWN").upper()
    equity = str(_field(regime, "equity_trend_regime", "UNKNOWN") or "UNKNOWN").upper()
    volatility = str(_field(regime, "volatility_regime", "UNKNOWN") or "UNKNOWN").upper()
    label = REGIME_LABELS.get(overall, "Market picture incomplete")
    if overall == "UNKNOWN":
        return label, "The report could not resolve enough market data to describe the backdrop."
    equity_text = {
        "BULL": "the broad market is rising",
        "BEAR": "the broad market is falling",
        "SIDEWAYS": "the broad market is moving sideways",
        "UNKNOWN": "the market trend is unclear",
    }.get(equity, "the market trend is unclear")
    volatility_text = {
        "HIGH_VOL": "price swings are wider than usual",
        "NORMAL_VOL": "price swings are near their usual range",
        "LOW_VOL": "price swings are calmer than usual",
        "UNKNOWN": "the size of recent price swings is unclear",
    }.get(volatility, "the size of recent price swings is unclear")
    if overall == "RISK_OFF":
        summary = f"The backdrop is cautious: {equity_text}; {volatility_text}."
    elif overall == "RISK_ON":
        summary = f"The backdrop is supportive: {equity_text}; {volatility_text}."
    else:
        summary = f"The backdrop is mixed: {equity_text}; {volatility_text}."
    return label, summary


def _statement_note(output: Any, snapshot: Any) -> tuple[str, int | None]:
    effective_age = _field(output, "effective_statement_age_days")
    annual_age = _field(output, "annual_statement_age_days")
    age = int(effective_age) if effective_age is not None else (
        int(annual_age) if annual_age is not None else None
    )
    basis = str(_field(output, "statement_basis", "audited_annual") or "audited_annual")
    period = str(
        _field(output, "effective_period_end")
        or _field(output, "fiscal_period_end")
        or _field(snapshot, "fiscal_period_end", "")
    )
    if age is None:
        return "The age of the financial statements could not be confirmed.", None
    if basis == "unaudited_interim_ttm":
        return (
            f"The score uses unaudited recent quarterly results through {period}; "
            f"the scored figures were {age} days old.",
            age,
        )
    return (
        f"The score uses annual financial statements through {period}; "
        f"the scored figures were {age} days old.",
        age,
    )


def _peer_note(output: Any) -> str:
    peer_quality = str(_field(output, "peer_quality", "") or "").lower()
    peer_type = str(_field(output, "peer_group_type", "unknown") or "unknown").lower()
    peer_label = str(_field(output, "peer_group_label", "") or "")
    peer_count = int(_field(output, "peer_count", 0) or 0)
    if peer_quality == "sector_robust":
        return f"Compared with {peer_count} companies in {peer_label or 'the same sector'}."
    if peer_quality == "sector_thin" or peer_type == "sector":
        return (
            f"Compared with a thin group of {peer_count} companies in "
            f"{peer_label or 'the same sector'}; valuation ranking is withheld."
        )
    if peer_quality == "market_fallback" or peer_type == "market":
        return (
            f"Compared with {peer_count} companies in the wider {peer_label or 'market'} "
            "because a strong same-sector group was unavailable; valuation ranking is withheld."
        )
    return "The comparison group was limited, so peer-relative conclusions need extra caution."


def _metric_views(output: Any, sector: str) -> list[MetricView]:
    evidence = list(_field(output, "evidence", []) or [])
    key_metrics = dict(_field(output, "key_metrics", {}) or {})
    selected: list[tuple[str, Any, Any, str]] = []
    seen: set[str] = set()
    for point in evidence:
        raw_name = str(_field(point, "metric", "") or "")
        key = metric_key(raw_name)
        if not key or key in seen:
            continue
        selected.append(
            (
                key,
                _field(point, "value"),
                _field(point, "peer_median"),
                str(_field(point, "impact", "neutral") or "neutral"),
            )
        )
        seen.add(key)
    registry_order = {key: index for index, key in enumerate(TERMS)}
    ordered_key_metrics = sorted(
        key_metrics.items(),
        key=lambda item: (
            registry_order.get(metric_key(str(item[0])) or "", len(registry_order)),
            str(item[0]),
        ),
    )
    for raw_key, value in ordered_key_metrics:
        key = metric_key(str(raw_key))
        if not key or key in seen or value is None:
            continue
        selected.append((key, value, None, "neutral"))
        seen.add(key)
    views: list[MetricView] = []
    peer_count = int(_field(output, "peer_count", 0) or 0)
    for key, value, peer_median, impact in selected:
        term = term_for(key)
        if term is None or not term.applies_to(sector):
            continue
        raw_value = _number(value)
        raw_peer_median = _number(peer_median)
        health = assess_metric_health(key, raw_value)
        normalized_impact = impact if impact in {"positive", "negative"} else "neutral"
        if term.higher_is_better is True:
            model_direction = "higher"
            direction_text = "The ranking model rewards higher values for this factor."
        elif term.higher_is_better is False:
            model_direction = "lower"
            direction_text = "The ranking model rewards lower values for this factor."
        else:
            model_direction = "conditional"
            direction_text = "The ranking model treats this factor conditionally."
        formatted_value = format_metric_value(term, raw_value)
        if raw_peer_median is None:
            peer_text = "No reliable peer comparison was available."
            formatted_peer = "Not available"
        else:
            formatted_peer = format_metric_value(term, raw_peer_median)
            peer_text = (
                f"Company {formatted_value} vs peer median {formatted_peer} "
                f"(group size {peer_count}). {direction_text}"
            )
        interpretation = term.interpretation
        if term.caveat:
            interpretation = f"{interpretation} {term.caveat}"
        views.append(
            MetricView(
                key=key,
                plain_name=term.plain_name,
                technical_name=term.technical_name,
                value=formatted_value,
                meaning=term.meaning,
                interpretation=interpretation,
                peer_text=peer_text,
                impact=normalized_impact,  # type: ignore[arg-type]
                raw_value=raw_value,
                formatted_value=formatted_value,
                unit=("percentage points" if term.format_kind == "percentage_points" else term.format_kind),
                peer_median_raw=raw_peer_median,
                peer_median_formatted=formatted_peer,
                peer_count=peer_count,
                model_direction=model_direction,  # type: ignore[arg-type]
                absolute_health_status=health.status,
                absolute_health_note=health.absolute_health_note,
                plausibility_note=health.plausibility_note,
                caveat=term.caveat,
            )
        )
        if len(views) == 5:
            break
    return views


def _sentiment_label(score: float | None) -> str:
    if score is None:
        return "Not enough recent news evidence"
    if score >= 0.35:
        return "Mostly positive recent coverage"
    if score <= -0.35:
        return "Mostly negative recent coverage"
    return "Recent coverage is mixed or neutral"


def _news_points(sentiment: Any) -> list[str]:
    narrative = _field(sentiment, "narrative")
    claims: list[str] = []
    for driver in list(_field(narrative, "drivers", []) or []):
        claim = _clean_sentence(_field(driver, "claim", ""))
        if claim:
            claims.append(claim)
    if not claims:
        claims = [
            _clean_sentence(item)
            for item in list(_field(sentiment, "interpretability_drivers", []) or [])
        ]
    return [claim for claim in claims if claim][:4]


def _http_url(value: Any) -> str:
    url = str(value or "").strip()
    parsed = urlparse(url)
    return url if parsed.scheme.lower() in {"http", "https"} and parsed.netloc else ""


def _story_identity(url: str, title: str, source: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return f"url:{parsed.scheme.lower()}://{parsed.netloc.lower()}{parsed.path.rstrip('/')}"
    normalized_title = re.sub(r"[^a-z0-9]+", "", title.lower())
    return f"internal:{source.lower()}:{normalized_title}"


def _anchored_urls(sentiment: Any) -> set[str]:
    urls: set[str] = set()
    narrative = _field(sentiment, "narrative")
    for driver in list(_field(narrative, "drivers", []) or []):
        for anchor in list(_field(driver, "anchors", []) or []):
            url = _http_url(_field(anchor, "canonical_url", ""))
            if url:
                urls.add(url)
    deception = _field(sentiment, "deception")
    for anchor in list(_field(deception, "flagged_hedges", []) or []):
        url = _http_url(_field(anchor, "canonical_url", ""))
        if url:
            urls.add(url)
    return urls


def _sources_used(sentiment: Any) -> int:
    total = 0
    for modality in ("news", "social", "transcript"):
        metric = _field(_field(sentiment, "modalities", {}) or {}, modality)
        try:
            total += max(0, int(_field(metric, "sample_size", 0) or 0))
        except (TypeError, ValueError):
            continue
    return total


def _source_links(
    state: dict[str, Any],
    ticker: str,
    sentiment: Any,
    used_count: int,
) -> list[SourceLinkView]:
    links: list[SourceLinkView] = []
    seen: set[str] = set()
    anchors = _anchored_urls(sentiment)

    def add_link(*, url_value: Any, title_value: Any, source_value: Any, published_value: Any) -> bool:
        url = _http_url(url_value)
        title = str(title_value or "Source article")
        source = str(source_value or (urlparse(url).netloc if url else ""))
        identity = _story_identity(url, title, source)
        if not url or identity in seen:
            return False
        if anchors and url not in anchors:
            return False
        if not anchors and used_count <= len(links):
            return False
        seen.add(identity)
        links.append(
            SourceLinkView(
                title=_clean_sentence(title),
                source=source,
                published=str(published_value or "")[:10],
                url=url,
            )
        )
        return len(links) == 4

    for payload in list((state.get("text_corpus_stream", {}) or {}).get(ticker, []) or []):
        if add_link(
            url_value=_field(payload, "canonical_url", ""),
            title_value=_field(payload, "title") or _field(payload, "headline"),
            source_value=_field(payload, "source_name") or _field(payload, "source"),
            published_value=_field(payload, "published_at", ""),
        ):
            return links
    digest = (state.get("news_digest", {}) or {}).get(ticker)
    for item in list(_field(digest, "items", []) or []):
        if add_link(
            url_value=_field(item, "url", ""),
            title_value=_field(item, "headline", "Source article"),
            source_value=_field(item, "source", ""),
            published_value=_field(item, "published_date", ""),
        ):
            break
    return links


def _sources_screened(state: dict[str, Any], ticker: str) -> int:
    identities: set[str] = set()
    for payload in list((state.get("text_corpus_stream", {}) or {}).get(ticker, []) or []):
        url = str(_field(payload, "canonical_url", "") or "")
        title = str(_field(payload, "title") or _field(payload, "headline") or "")
        source = str(_field(payload, "source_name") or _field(payload, "source") or "")
        identities.add(_story_identity(url, title, source))
    digest = (state.get("news_digest", {}) or {}).get(ticker)
    for item in list(_field(digest, "items", []) or []):
        url = str(_field(item, "url", "") or "")
        title = str(_field(item, "headline", "") or "")
        source = str(_field(item, "source", "") or "")
        identities.add(_story_identity(url, title, source))
    return len(identities)


def _score_steps(rec: Any) -> list[ScoreStepView]:
    steps: list[ScoreStepView] = []
    public_keys = {
        "fundamental_base": "business_score",
        "sentiment_adjustment": "recent_news",
        "regime_adjustment": "market_backdrop",
        "ownership_adjustment": "ownership_risk",
        "score_cap": "score_range",
    }
    for item in list(_field(rec, "score_contributions", []) or []):
        key = str(_field(item, "key", "") or "")
        points = _number(_field(item, "points")) or 0.0
        explanation = {
            "fundamental_base": "Starting score from the company's financial results compared with peers.",
            "sentiment_adjustment": "Change for the tone and strength of recent news evidence.",
            "regime_adjustment": "Change for the wider market backdrop and investment horizon.",
            "ownership_adjustment": "Change for filed ownership or promoter-risk evidence.",
            "score_cap": "Keeps the final score inside the 0 to 100 range.",
        }.get(key, "A transparent adjustment used to reconcile the final score.")
        steps.append(
            ScoreStepView(
                key=public_keys.get(key, "other_adjustment"),
                label=CONTRIBUTION_LABELS.get(key, key.replace("_", " ").title()),
                points=points,
                explanation=explanation,
            )
        )
    return steps


def _boundary_text(rec: Any) -> str:
    score = _number(_field(rec, "combined_score")) or 0.0
    distances = _field(rec, "boundary_distances", {}) or {}
    upgrade = distances.get("next_upgrade_label")
    downgrade = distances.get("next_downgrade_label")
    up_points = _number(distances.get("next_upgrade_points"))
    down_points = _number(distances.get("next_downgrade_points"))
    options: list[tuple[float, str]] = []
    if upgrade and up_points is not None:
        options.append(
            (up_points, f"rise {up_points:.1f} points to move to {_plain_label(upgrade)}")
        )
    if downgrade and down_points is not None:
        options.append(
            (down_points, f"fall {down_points:.1f} points to move to {_plain_label(downgrade)}")
        )
    if not options:
        return f"The score is {score:.1f} out of 100 and is not near a higher category."
    distance, wording = min(options, key=lambda item: item[0])
    prefix = "This is a close call." if bool(_field(rec, "near_boundary", False)) else "What would change the view?"
    return f"{prefix} The score is {score:.1f} and would need to {wording}."


def _callouts(
    output: Any,
    rec: Any,
    metrics: list[MetricView],
    statement_age: int | None,
    statement_note: str,
) -> list[CalloutView]:
    callouts: list[CalloutView] = []
    assessment = _field(rec, "confidence_assessment")
    confidence_raw = str(_field(assessment, "label", _field(rec, "adjusted_confidence", "low")) or "low")
    agreement = _number(_field(assessment, "signal_agreement"))
    if statement_age is not None and statement_age > 365:
        callouts.append(
            CalloutView(
                kind="caution",
                icon="!",
                title="Old financial information",
                body=statement_note,
            )
        )
    if bool(_field(rec, "near_boundary", False)):
        callouts.append(
            CalloutView(
                kind="caution",
                icon="!",
                title="The category could change with small score movements",
                body=_boundary_text(rec),
            )
        )
    if confidence_raw in {"low", "very low"}:
        limiting = _limiting_factor(assessment)
        callouts.append(
            CalloutView(
                kind="caution",
                icon="!",
                title=_confidence_label(confidence_raw),
                body=(
                    f"The main limitation is that {limiting}."
                    if limiting
                    else "Treat this score as a starting point for your own research "
                    "rather than a conclusion."
                ),
            )
        )
    if agreement is not None and agreement < 0.40:
        callouts.append(
            CalloutView(
                kind="key",
                icon="i",
                title="The signals disagree",
                body="The company financials, recent news and market backdrop point in different directions.",
            )
        )
    health_caution = next(
        (
            metric
            for metric in metrics
            if metric.absolute_health_status in {"caution", "implausible"}
        ),
        None,
    )
    if health_caution is not None:
        detail = health_caution.plausibility_note or health_caution.absolute_health_note
        callouts.append(
            CalloutView(
                kind="caution",
                icon="!",
                title=f"Check {health_caution.plain_name.lower()}",
                body=f"{health_caution.value}. {detail}",
            )
        )
    positive = next(
        (
            metric
            for metric in metrics
            if metric.impact == "positive"
            and metric.absolute_health_status == "healthy"
            and not metric.plausibility_note
        ),
        None,
    )
    if positive is not None:
        callouts.append(
            CalloutView(
                kind="positive",
                icon="+",
                title="A notable strength",
                body=f"{positive.plain_name}: {positive.value}. {positive.peer_text}",
            )
        )
    unique: list[CalloutView] = []
    seen: set[tuple[str, str]] = set()
    for item in callouts:
        identity = (item.kind, item.title)
        if identity in seen:
            continue
        seen.add(identity)
        unique.append(item)
        if len(unique) == 3:
            break
    return unique


def _caution_points(rec: Any, output: Any) -> list[str]:
    suppressed_dimensions = dict(_field(output, "suppressed_dimensions", {}) or {})
    suppressed_metrics = dict(_field(output, "suppressed_metrics", {}) or {})
    values = [
        *list(_field(rec, "risk_warnings", []) or []),
        *list(_field(output, "red_flags", []) or []),
        *(
            f"{name.replace('_', ' ').title()} dimension unavailable: {reason}"
            for name, reason in sorted(suppressed_dimensions.items())
            if name != "all"
        ),
        *(
            f"{name.replace('_', ' ').title()} excluded from scoring: {reason}"
            for name, reason in sorted(suppressed_metrics.items())
        ),
    ]
    cleaned: list[str] = []
    for value in values:
        text = _clean_sentence(value)
        if text and text not in cleaned:
            cleaned.append(text)
        if len(cleaned) == 4:
            break
    return cleaned


def build_retail_report_view(state: dict[str, Any]) -> RetailRunView:
    outputs = list(state.get("fundamental_outputs", []) or [])
    outputs_by_ticker = {str(_field(item, "ticker", "")): item for item in outputs}
    snapshots = list(state.get("fundamental_snapshots", []) or [])
    snapshots_by_ticker = {str(_field(item, "ticker", "")): item for item in snapshots}
    recs = list(state.get("combined_recommendations", []) or [])
    recs_by_ticker = {str(_field(item, "ticker", "")): item for item in recs}
    sentiment_by_ticker = state.get("sentiment_outputs", {}) or {}
    tickers = [str(item) for item in state.get("tickers", []) or []]
    tickers = sorted(
        tickers or list(outputs_by_ticker),
        key=lambda ticker: -(
            _number(_field(recs_by_ticker.get(ticker), "combined_score")) or -1.0
        ),
    )
    market_label, market_summary = _market_summary(state.get("regime_output"))
    stocks: list[RetailStockView] = []
    unavailable: list[UnavailableStockView] = []
    total_screened = 0
    total_used = 0
    for ticker in tickers:
        output = outputs_by_ticker.get(ticker)
        snapshot = snapshots_by_ticker.get(ticker)
        rec = recs_by_ticker.get(ticker)
        sentiment = sentiment_by_ticker.get(ticker)

        # A ticker with no recommendation was never scored. Presenting it in the
        # scored table would give it a 0.0, which a reader interprets as a
        # verdict rather than an absence of data. Report it separately instead.
        if rec is None or output is None:
            reason, detail = _unavailable_reason(state, ticker, output, snapshot)
            unavailable.append(
                UnavailableStockView(ticker=ticker, reason=reason, detail=detail)
            )
            continue
        sector = str(_field(snapshot, "sector", "") or "Sector not classified")
        if sector.strip().upper() in {"UNKNOWN", "UNCLASSIFIED", "N/A"}:
            sector = "Sector not classified"
        industry = str(_field(snapshot, "industry", "") or "Industry not classified")
        if industry.strip().upper() in {"UNKNOWN", "UNCLASSIFIED", "N/A"}:
            industry = "Industry not classified"
        score = _number(_field(rec, "combined_score")) or 0.0
        system_view = _plain_label(
            _field(rec, "published_label", _field(rec, "final_label", "HOLD"))
        )
        assessment = _field(rec, "confidence_assessment")
        confidence_raw = str(
            _field(assessment, "label", _field(rec, "adjusted_confidence", "low"))
            or "low"
        ).lower()
        confidence_label = _confidence_label(confidence_raw)
        evidence_sufficiency = _number(_field(assessment, "evidence_sufficiency"))
        signal_agreement = _number(_field(assessment, "signal_agreement"))
        evidence_numbers = (
            "Evidence sufficiency "
            f"{evidence_sufficiency * 100:.0f}%" if evidence_sufficiency is not None
            else "Evidence sufficiency not available"
        )
        evidence_numbers += (
            f"; signal agreement {signal_agreement * 100:.0f}%."
            if signal_agreement is not None
            else "; signal agreement not available."
        )
        limiting = _limiting_factor(assessment)
        # Confidence and its limiting factor must not be joined causally. A
        # limiting factor never *causes* high confidence, so "high confidence
        # because the ranking model was unavailable" is a non-sequitur. Strong
        # confidence takes a concessive framing, weak confidence a causal one,
        # and when no specific factor is known the clause is dropped entirely
        # rather than restated as "the evidence has limits".
        strong = confidence_raw in {"high", "very high"}
        confidence_word = _confidence_adjective(confidence_raw)
        if limiting and strong:
            confidence_explanation = (
                f"{confidence_label}. {evidence_numbers} The main gap in the evidence is that {limiting}. "
                "These measures describe completeness and agreement, not the chance of being correct."
            )
            summary_confidence = (
                f"Evidence for that reading is {confidence_word}, though {limiting}."
            )
        elif limiting:
            confidence_explanation = (
                f"{confidence_label}. {evidence_numbers} It is limited mainly because {limiting}. "
                "These measures describe completeness and agreement, not the chance of being correct."
            )
            summary_confidence = (
                f"Evidence for that reading is {confidence_word}, mainly because {limiting}."
            )
        else:
            confidence_explanation = (
                f"{confidence_label}. {evidence_numbers} "
                "These measures describe completeness and agreement, not the chance of being correct."
            )
            summary_confidence = f"Evidence for that reading is {confidence_word}."
        statement_note, statement_age = _statement_note(output, snapshot)
        metrics = _metric_views(output, sector)
        callouts = _callouts(output, rec, metrics, statement_age, statement_note)
        summary = (
            f"{ticker} scores {score:.1f} out of 100 and the system view is "
            f"{system_view.lower()}. {summary_confidence}"
        )
        sentiment_score = _number(_field(sentiment, "composite_score"))
        sources_used = _sources_used(sentiment)
        sources_screened = _sources_screened(state, ticker)
        links = _source_links(state, ticker, sentiment, sources_used)
        total_screened += sources_screened
        total_used += sources_used
        news_points = _news_points(sentiment)
        if sentiment_score is None:
            sentiment_explanation = (
                "There was not enough scored recent coverage to move the company score."
            )
        else:
            sentiment_explanation = (
                f"The recent-news score is {sentiment_score:+.2f} on a scale from -1 "
                "(very negative) to +1 (very positive)."
            )
        price_facts = _price_facts(state, ticker, snapshot)
        business_profile = _business_profile(state, ticker)
        financial_trends = _financial_trends(snapshot)
        recent_developments = _recent_developments(state, ticker)
        phase8_enabled = bool(state.get("enable_phase8_analysis", False))
        capital_enabled = bool(
            state.get("enable_capital_returns", False)
            or state.get("enable_valuation", False)
            or phase8_enabled
        )
        capital_returns = calculate_capital_returns(snapshot) if capital_enabled else None
        valuation = (
            calculate_valuation(
                snapshot,
                price_facts,
                capital_returns,
                evidence_sufficiency=evidence_sufficiency,
            )
            if bool(state.get("enable_valuation", False) or phase8_enabled) and capital_returns is not None
            else None
        )
        long_term_analysis = (
            calculate_long_term_analysis(
                snapshot,
                output,
                (state.get("ownership_overlays", {}) or {}).get(ticker),
                business_profile,
                price_facts,
                financial_trends,
                recent_developments,
                capital_returns,
                valuation,
            )
            if phase8_enabled and capital_returns is not None and valuation is not None
            else None
        )
        stocks.append(
            RetailStockView(
                ticker=ticker,
                sector=sector,
                industry=industry,
                score=score,
                score_text=f"{score:.1f} out of 100",
                system_view=system_view,
                confidence_label=confidence_label,
                confidence_explanation=confidence_explanation,
                evidence_sufficiency=_number(_field(assessment, "evidence_sufficiency")),
                signal_agreement=_number(_field(assessment, "signal_agreement")),
                summary=summary,
                statement_note=statement_note,
                peer_note=_peer_note(output),
                metrics=metrics,
                sentiment_score=sentiment_score,
                sentiment_label=_sentiment_label(sentiment_score),
                sentiment_explanation=sentiment_explanation,
                news_points=news_points,
                source_links=links,
                source_count=sources_screened,
                sources_screened=sources_screened,
                sources_used=sources_used,
                score_steps=_score_steps(rec),
                boundary_text=_boundary_text(rec),
                callouts=callouts,
                caution_points=_caution_points(rec, output),
                price_facts=price_facts,
                business_profile=business_profile,
                financial_trends=financial_trends,
                recent_developments=recent_developments,
                capital_returns=capital_returns,
                valuation=valuation,
                long_term_analysis=long_term_analysis,
            )
        )
    return RetailRunView(
        run_id=str(state.get("run_id", "") or ""),
        as_of_date=str(state.get("as_of_date", "") or ""),
        market=str(state.get("market", "") or ""),
        horizon=str(state.get("horizon", "") or ""),
        horizon_label=_horizon_label(state.get("horizon")),
        market_label=market_label,
        market_summary=market_summary,
        source_count=total_screened,
        sources_screened=total_screened,
        sources_used=total_used,
        stocks=stocks,
        unavailable_stocks=unavailable,
        view_version=(
            LONG_TERM_REPORT_VIEW_VERSION
            if bool(state.get("enable_phase8_analysis", False))
            else VALUATION_REPORT_VIEW_VERSION
            if bool(state.get("enable_valuation", False))
            else CAPITAL_RETURNS_REPORT_VIEW_VERSION
            if bool(state.get("enable_capital_returns", False))
            else "retail-view-v3"
        ),
    )


def retail_narrative_text(view: RetailRunView) -> str:
    parts = [view.market_summary]
    for missing in view.unavailable_stocks:
        parts.append(f"{missing.ticker} could not be scored. {missing.reason}")
    for stock in view.stocks:
        parts.extend(
            [
                stock.summary,
                stock.statement_note,
                stock.confidence_explanation,
                stock.sentiment_explanation,
                stock.boundary_text,
                *stock.news_points,
                *stock.caution_points,
            ]
        )
        for metric in stock.metrics:
            parts.extend([metric.meaning, metric.interpretation, metric.peer_text])
    return "\n".join(part for part in parts if part)
