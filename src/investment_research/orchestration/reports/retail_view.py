"""Deterministic adapter from orchestrator state to plain retail report data."""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import urlparse

from investment_research.orchestration.reports.terminology import (
    CONFIDENCE_LABELS,
    CONTRIBUTION_LABELS,
    REGIME_LABELS,
    SYSTEM_VIEW_LABELS,
    format_metric_value,
    metric_key,
    term_for,
)
from investment_research.orchestration.reports.view_models import (
    CalloutView,
    MetricView,
    RetailRunView,
    RetailStockView,
    ScoreStepView,
    SourceLinkView,
    UnavailableStockView,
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
    return parsed if parsed == parsed else None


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

    if "eligibility" in joined or "incomplete" in joined or "incomplete" in status_lower:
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
    peer_type = str(_field(output, "peer_group_type", "unknown") or "unknown").lower()
    peer_label = str(_field(output, "peer_group_label", "") or "")
    peer_count = int(_field(output, "peer_count", 0) or 0)
    if peer_type == "sector":
        return f"Compared with {peer_count} companies in {peer_label or 'the same sector'}."
    if peer_type == "market":
        return (
            f"Compared with {peer_count} companies in the wider {peer_label or 'market'} "
            "because a strong same-sector group was unavailable."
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
    for raw_key, value in key_metrics.items():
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
        normalized_impact = impact if impact in {"positive", "negative"} else "neutral"
        if peer_median is None:
            peer_text = "No reliable peer comparison was available."
        else:
            peer_value = format_metric_value(term, peer_median)
            direction = "stronger" if normalized_impact == "positive" else "weaker"
            peer_text = (
                f"{direction.title()} signal than the typical comparison company "
                f"({peer_value}; group size {peer_count})."
            )
        interpretation = term.interpretation
        if term.caveat:
            interpretation = f"{interpretation} {term.caveat}"
        views.append(
            MetricView(
                key=key,
                plain_name=term.plain_name,
                technical_name=term.technical_name,
                value=format_metric_value(term, value),
                meaning=term.meaning,
                interpretation=interpretation,
                peer_text=peer_text,
                impact=normalized_impact,  # type: ignore[arg-type]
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


def _source_links(state: dict[str, Any], ticker: str) -> list[SourceLinkView]:
    links: list[SourceLinkView] = []
    seen: set[str] = set()
    for payload in list((state.get("text_corpus_stream", {}) or {}).get(ticker, []) or []):
        url = str(_field(payload, "canonical_url", "") or "")
        title = str(_field(payload, "title") or _field(payload, "headline") or "Source article")
        if not url or url in seen:
            continue
        seen.add(url)
        links.append(
            SourceLinkView(
                title=_clean_sentence(title),
                source=str(_field(payload, "source_name") or _field(payload, "source") or urlparse(url).netloc),
                published=str(_field(payload, "published_at", "") or "")[:10],
                url=url,
            )
        )
        if len(links) == 4:
            return links
    digest = (state.get("news_digest", {}) or {}).get(ticker)
    for item in list(_field(digest, "items", []) or []):
        url = str(_field(item, "url", "") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        links.append(
            SourceLinkView(
                title=_clean_sentence(_field(item, "headline", "Source article")),
                source=str(_field(item, "source", "") or urlparse(url).netloc),
                published=str(_field(item, "published_date", "") or ""),
                url=url,
            )
        )
        if len(links) == 4:
            break
    return links


def _source_count(state: dict[str, Any], ticker: str) -> int:
    urls: set[str] = set()
    for payload in list((state.get("text_corpus_stream", {}) or {}).get(ticker, []) or []):
        url = str(_field(payload, "canonical_url", "") or "")
        if url:
            urls.add(url)
    digest = (state.get("news_digest", {}) or {}).get(ticker)
    for item in list(_field(digest, "items", []) or []):
        url = str(_field(item, "url", "") or "")
        if url:
            urls.add(url)
    return len(urls)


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
    positive = next((metric for metric in metrics if metric.impact == "positive"), None)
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
    values = [
        *list(_field(rec, "risk_warnings", []) or []),
        *list(_field(output, "red_flags", []) or []),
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
    total_sources = 0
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
        sector = str(_field(snapshot, "sector", "") or "Sector not available")
        industry = str(_field(snapshot, "industry", "") or "Industry not available")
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
                f"{confidence_label}. The main gap in the evidence is that {limiting}. "
                "This describes data completeness and signal agreement, not the chance of being correct."
            )
            summary_confidence = (
                f"Confidence in that reading is {confidence_word}, though {limiting}."
            )
        elif limiting:
            confidence_explanation = (
                f"{confidence_label}, mainly because {limiting}. "
                "This describes data completeness and signal agreement, not the chance of being correct."
            )
            summary_confidence = (
                f"Confidence in that reading is {confidence_word}, mainly because {limiting}."
            )
        else:
            confidence_explanation = (
                f"{confidence_label}. "
                "This describes data completeness and signal agreement, not the chance of being correct."
            )
            summary_confidence = f"Confidence in that reading is {confidence_word}."
        statement_note, statement_age = _statement_note(output, snapshot)
        metrics = _metric_views(output, sector)
        callouts = _callouts(output, rec, metrics, statement_age, statement_note)
        summary = (
            f"{ticker} scores {score:.1f} out of 100 and the system view is "
            f"{system_view.lower()}. {summary_confidence}"
        )
        sentiment_score = _number(_field(sentiment, "composite_score"))
        links = _source_links(state, ticker)
        source_count = _source_count(state, ticker)
        total_sources += source_count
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
                source_count=source_count,
                score_steps=_score_steps(rec),
                boundary_text=_boundary_text(rec),
                callouts=callouts,
                caution_points=_caution_points(rec, output),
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
        source_count=total_sources,
        stocks=stocks,
        unavailable_stocks=unavailable,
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
