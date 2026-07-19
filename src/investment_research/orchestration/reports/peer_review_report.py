"""Markdown report renderer for peer-reviewable orchestrator state."""

from __future__ import annotations

from investment_research.output.fundamental.ranked_view import assign_label
from investment_research.orchestration.state import StockOrchestratorState


def _metric_summary(metric) -> str:
    if metric is None:
        return "N/A"
    score = _object_field(metric, "score")
    confidence = _object_field(metric, "confidence")
    try:
        return f"{float(score):+.2f} ({float(confidence):.2f})"
    except (TypeError, ValueError):
        return "N/A"


def _payload_field(payload, field: str, default: str = "") -> str:
    if isinstance(payload, dict):
        value = payload.get(field, default)
    else:
        value = getattr(payload, field, default)
    return str(value or default)


def _truncate(text: str, limit: int = 220) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: limit - 3].rstrip() + "..."


def _object_field(payload, field: str, default=None):
    if payload is None:
        return default
    if isinstance(payload, dict):
        return payload.get(field, default)
    return getattr(payload, field, default)


def _sentiment_modality(output, modality: str):
    modalities = _object_field(output, "modalities", {}) or {}
    metric = _object_field(modalities, modality)
    if metric is not None:
        return metric
    return _object_field(output, f"{modality}_sentiment")


def _sentiment_deception_risk(output) -> str:
    deception = _object_field(output, "deception")
    if deception is not None:
        return str(_object_field(deception, "risk_level", "LOW"))
    return str(_object_field(output, "executive_deception_risk", "LOW"))


def _sentiment_drivers(output) -> list[str]:
    narrative = _object_field(output, "narrative")
    if narrative is not None:
        drivers = _object_field(narrative, "drivers", []) or []
        claims = [str(_object_field(driver, "claim", "")).strip() for driver in drivers]
        claims = [claim for claim in claims if claim]
        if claims:
            return claims
        plain_english = str(_object_field(narrative, "plain_english", "")).strip()
        if plain_english:
            return [plain_english]
    return [str(item) for item in (_object_field(output, "interpretability_drivers", []) or [])]


def _regime_feature_items(regime_output) -> list[tuple[str, object]]:
    features = _object_field(regime_output, "features_used", {}) or {}
    if hasattr(features, "items"):
        return list(features.items())
    return []


def _format_regime_feature(value) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):
        return str(value)


def render_report(state: StockOrchestratorState) -> str:
    """Render a compact Markdown report from final orchestrator state."""

    outputs = list(state.get("fundamental_outputs", []))
    diagnostics = list(state.get("diagnostics", []))
    errors = state.get("errors", {})
    sentiment_outputs = state.get("sentiment_outputs", {})
    text_corpus = state.get("text_corpus_stream", {})
    regime_output = state.get("regime_output")
    combined_recommendations = list(state.get("combined_recommendations", []))

    lines = [
        "# Stock Orchestrator Run Report",
        "",
        f"- Run ID: {state.get('run_id', '')}",
        f"- As of date: {state.get('as_of_date', '')}",
        f"- Horizon: {state.get('horizon', '')}",
        f"- Requested tickers: {len(state.get('tickers', []))}",
        f"- Fundamental outputs: {len(outputs)}",
        f"- Combined recommendations: {len(combined_recommendations)}",
        "",
        "## Combined Recommendations",
        "",
        "| Ticker | Final Label | Base Label | Combined Score | Confidence | Key Modifiers | Risk Warnings |",
        "| --- | --- | --- | ---: | --- | --- | --- |",
    ]

    if combined_recommendations:
        for recommendation in combined_recommendations:
            modifiers = "; ".join(_object_field(recommendation, "modifiers", [])[:3]) or "None"
            warnings = "; ".join(_object_field(recommendation, "risk_warnings", [])[:3]) or "None"
            lines.append(
                f"| {_object_field(recommendation, 'ticker', '')} | "
                f"{_object_field(recommendation, 'final_label', '')} | "
                f"{_object_field(recommendation, 'base_label', '')} | "
                f"{float(_object_field(recommendation, 'combined_score', 0.0)):.2f} | "
                f"{_object_field(recommendation, 'adjusted_confidence', '')} | "
                f"{modifiers} | {warnings} |"
            )
        lines.extend(["", "Recommendation Explanations:"])
        for recommendation in combined_recommendations:
            explanation = _object_field(recommendation, "explanation", "") or "No explanation generated."
            source = _object_field(recommendation, "explanation_source", "deterministic")
            model = _object_field(recommendation, "explanation_model", None)
            model_text = f", model={model}" if model else ""
            lines.append(f"- {_object_field(recommendation, 'ticker', '')}: {explanation} ({source}{model_text})")
    else:
        lines.append("| N/A | N/A | N/A | N/A | N/A | N/A | N/A |")

    lines.extend(
        [
        "",
        "## Fundamental Ranking",
        "",
        "| Ticker | Label | Alpha Score | Confidence | Top Drivers | Red Flags |",
        "| --- | --- | ---: | --- | --- | --- |",
        ]
    )

    for output in sorted(outputs, key=lambda item: item.alpha_score, reverse=True):
        drivers = ", ".join(f"{name} ({value:+.2f})" for name, value in output.top_drivers) or "insufficient evidence"
        red_flags = "; ".join(output.red_flags[:3]) if output.red_flags else "None"
        lines.append(
            f"| {output.ticker} | {assign_label(output.alpha_score)} | "
            f"{output.alpha_score:.2f} | {output.confidence} | {drivers} | {red_flags} |"
        )

    lines.extend(
        [
            "",
            "## Sentiment Summary",
            "",
            "| Ticker | Composite | Conviction | News | Social | Transcript | Deception Risk |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ]
    )
    if sentiment_outputs:
        for ticker in sorted(sentiment_outputs):
            output = sentiment_outputs[ticker]
            composite = _object_field(output, "composite_score")
            conviction = _object_field(output, "conviction")
            composite_text = f"{float(composite):+.2f}" if composite is not None else "N/A"
            conviction_text = f"{float(conviction):.2f}" if conviction is not None else "N/A"
            lines.append(
                f"| {ticker} | {composite_text} | {conviction_text} | "
                f"{_metric_summary(_sentiment_modality(output, 'news'))} | "
                f"{_metric_summary(_sentiment_modality(output, 'social'))} | "
                f"{_metric_summary(_sentiment_modality(output, 'transcript'))} | "
                f"{_sentiment_deception_risk(output)} |"
            )
    else:
        lines.append("| N/A | N/A | N/A | N/A | N/A | N/A | N/A |")

    lines.extend(["", "## Sentiment Evidence", ""])
    if sentiment_outputs:
        for ticker in sorted(sentiment_outputs):
            output = sentiment_outputs[ticker]
            drivers = _sentiment_drivers(output) or ["No sentiment drivers were provided."]
            lines.append(f"### {ticker}")
            lines.append("")
            lines.append("Drivers:")
            lines.extend(f"- {driver}" for driver in drivers)

            payloads = text_corpus.get(ticker, [])
            lines.append("")
            lines.append("Source text:")
            if payloads:
                for payload in payloads:
                    source = _payload_field(
                        payload,
                        "source_name",
                        _payload_field(payload, "source", "Unknown"),
                    )
                    headline = _payload_field(
                        payload,
                        "title",
                        _payload_field(payload, "headline", "Untitled"),
                    )
                    body = _truncate(
                        _payload_field(
                            payload,
                            "body",
                            _payload_field(payload, "body_content", ""),
                        )
                    )
                    lines.append(f"- {source}: {headline} — {body}")
            else:
                lines.append("- No source text payloads were provided for this ticker.")
            lines.append("")
    else:
        lines.append("- No sentiment outputs were generated.")

    lines.extend(["", "## Regime Context", ""])
    if regime_output is not None:
        confidence = _object_field(regime_output, "confidence", 0.0)
        lines.extend(
            [
                "| Overall | Equity Trend | Volatility | Rates | Macro Growth | Confidence |",
                "| --- | --- | --- | --- | --- | ---: |",
                (
                    f"| {_object_field(regime_output, 'overall_regime', 'UNKNOWN')} | "
                    f"{_object_field(regime_output, 'equity_trend_regime', 'UNKNOWN')} | "
                    f"{_object_field(regime_output, 'volatility_regime', 'UNKNOWN')} | "
                    f"{_object_field(regime_output, 'rate_regime', 'UNKNOWN')} | "
                    f"{_object_field(regime_output, 'macro_growth_regime', 'UNKNOWN')} | "
                    f"{float(confidence):.2f} |"
                ),
                "",
                "Regime Drivers:",
            ]
        )
        drivers = list(_object_field(regime_output, "drivers", []) or [])
        if drivers:
            lines.extend(f"- {driver}" for driver in drivers)
        else:
            lines.append("- No regime drivers were generated.")

        lines.extend(["", "Regime Features:"])
        feature_items = _regime_feature_items(regime_output)
        if feature_items:
            lines.extend(f"- {name}: {_format_regime_feature(value)}" for name, value in feature_items)
        else:
            lines.append("- No regime feature values were recorded.")
    else:
        lines.append("- Regime output was not generated.")

    lines.extend(["", "## Diagnostics", ""])
    if diagnostics:
        lines.extend(f"- {item}" for item in diagnostics)
    else:
        lines.append("- None")

    lines.extend(["", "## Errors", ""])
    if errors:
        for ticker, messages in errors.items():
            for message in messages:
                lines.append(f"- {ticker}: {message}")
    else:
        lines.append("- None")

    return "\n".join(lines) + "\n"
