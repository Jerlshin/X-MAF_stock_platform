"""Markdown report renderer for peer-reviewable orchestrator state."""

from __future__ import annotations

from typing import TYPE_CHECKING

from investment_research.scoring.labels import assign_label

if TYPE_CHECKING:
    # Annotation-only: the renderer is handed the scored state but must not
    # depend on the execution layer that produced it. Reporting reads; it does
    # not participate in the pipeline.
    from investment_research.pipeline.state import StockOrchestratorState


def _metric_summary(metric) -> str:
    if metric is None:
        return "N/A"
    sample_size = _object_field(metric, "sample_size")
    if sample_size is not None and int(sample_size) <= 0:
        return "N/A (no evidence)"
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
    transcript = _sentiment_modality(output, "transcript")
    transcript_samples = _object_field(transcript, "sample_size")
    if transcript is None or (transcript_samples is not None and int(transcript_samples) <= 0):
        return "N/A (no transcript)"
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
    ingestion_status = state.get("ingestion_status", {})
    text_corpus = state.get("text_corpus_stream", {})
    regime_output = state.get("regime_output")
    combined_recommendations = list(state.get("combined_recommendations", []))
    ownership_overlays = state.get("ownership_overlays", {})
    ownership_status = state.get("ownership_status", {})
    evidence_context = state.get("recommendation_evidence_context", {})
    news_digest = state.get("news_digest", {}) or {}
    has_model_signal = any(output.model_ensemble_rank is not None for output in outputs)

    lines = [
        "# Stock Orchestrator Run Report",
        "",
        f"- Run ID: {state.get('run_id', '')}",
        f"- As of date: {state.get('as_of_date', '')}",
        f"- Horizon: {state.get('horizon', '')}",
        f"- Manifest digest: {state.get('manifest_digest', 'not captured')}",
        f"- Requested tickers: {len(state.get('tickers', []))}",
        f"- Fundamental outputs: {len(outputs)}",
        f"- Combined recommendations: {len(combined_recommendations)}",
        "",
        "## Combined Recommendations",
        "",
        "| Ticker | Published Label | Raw Label | Base Label | Combined Score | Analysis Confidence | Key Modifiers | Risk Warnings |",
        "| --- | --- | --- | --- | ---: | --- | --- | --- |",
    ]

    if combined_recommendations:
        for recommendation in combined_recommendations:
            modifiers = "; ".join(_object_field(recommendation, "modifiers", [])[:3]) or "None"
            warnings = "; ".join(_object_field(recommendation, "risk_warnings", [])[:3]) or "None"
            lines.append(
                f"| {_object_field(recommendation, 'ticker', '')} | "
                f"{_object_field(recommendation, 'published_label', _object_field(recommendation, 'final_label', ''))} | "
                f"{_object_field(recommendation, 'raw_label', _object_field(recommendation, 'final_label', ''))} | "
                f"{_object_field(recommendation, 'base_label', '')} | "
                f"{float(_object_field(recommendation, 'combined_score', 0.0)):.2f} | "
                f"{_object_field(_object_field(recommendation, 'confidence_assessment'), 'label', _object_field(recommendation, 'adjusted_confidence', ''))} | "
                f"{modifiers} | {warnings} |"
            )
        lines.extend(["", "Recommendation Explanations:"])
        for recommendation in combined_recommendations:
            explanation = _object_field(recommendation, "explanation", "") or "No explanation generated."
            source = _object_field(recommendation, "explanation_source", "deterministic")
            model = _object_field(recommendation, "explanation_model", None)
            model_text = f", model={model}" if model else ""
            lines.append(f"- {_object_field(recommendation, 'ticker', '')}: {explanation} ({source}{model_text})")
            llm_diagnostics = [
                str(item)
                for item in (_object_field(recommendation, "diagnostics", []) or [])
                if str(item).startswith("combiner_llm")
            ]
            for item in llm_diagnostics:
                lines.append(
                    f"  - Explanation fallback detail: {item}"
                )
    else:
        lines.append("| N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |")

    lines.extend(["", "Recommendation Confidence Basis:"])
    if combined_recommendations:
        for recommendation in combined_recommendations:
            assessment = _object_field(recommendation, "confidence_assessment")
            lines.append(
                f"- {_object_field(recommendation, 'ticker', '')}: "
                f"{_object_field(assessment, 'label', 'unknown')} "
                f"(E={float(_object_field(assessment, 'evidence_sufficiency', 0.0)):.3f}, "
                f"A={float(_object_field(assessment, 'signal_agreement', 0.0)):.3f}, "
                f"n={_object_field(assessment, 'n_signals', 0)}). "
                "This is evidence/agreement confidence, not calibrated reliability."
            )
    else:
        lines.append("- No recommendation confidence components were generated.")

    lines.extend(["", "## Combined Score Attribution", ""])
    for recommendation in combined_recommendations:
        ticker = _object_field(recommendation, "ticker", "")
        lines.extend(
            [
                f"### {ticker}",
                "",
                "| Component | Points | Reason |",
                "| --- | ---: | --- |",
            ]
        )
        contributions = list(_object_field(recommendation, "score_contributions", []) or [])
        for item in contributions:
            lines.append(
                f"| {_object_field(item, 'key', '')} | "
                f"{float(_object_field(item, 'points', 0.0)):+.2f} | "
                f"{_object_field(item, 'reason', '')} |"
            )
        reconciled = sum(
            float(_object_field(item, "points", 0.0)) for item in contributions
        )
        distances = _object_field(recommendation, "boundary_distances", {}) or {}
        lines.extend(
            [
                "",
                f"- Reconciled score: {reconciled:.2f}",
                f"- Near boundary: {bool(_object_field(recommendation, 'near_boundary', False))}",
                f"- Next upgrade: {distances.get('next_upgrade_label') or 'none'} "
                f"({distances.get('next_upgrade_points') if distances.get('next_upgrade_points') is not None else 'N/A'} points)",
                f"- Label publication: {_object_field(recommendation, 'label_policy_reason', 'Raw label published.')}",
                "",
            ]
        )

    lines.extend(
        [
        "",
        "## Fundamental Ranking",
        "",
        "| Ticker | Label | Alpha Score | Data Confidence | Peer Universe | Top Drivers | Red Flags |",
        "| --- | --- | ---: | --- | --- | --- | --- |",
        ]
    )

    for output in sorted(outputs, key=lambda item: item.alpha_score, reverse=True):
        drivers = ", ".join(f"{name} ({value:+.2f})" for name, value in output.top_drivers) or "insufficient evidence"
        red_flags = "; ".join(output.red_flags[:3]) if output.red_flags else "None"
        lines.append(
            f"| {output.ticker} | {assign_label(output.alpha_score)} | "
            f"{output.alpha_score:.2f} | {output.confidence} | "
            f"{output.peer_group_type or 'unknown'}:{output.peer_group_label or 'unknown'} "
            f"(n={output.peer_count or 0}) | {drivers} | {red_flags} |"
        )

    lines.extend(["", "## Score Evidence (why these scores)", ""])
    if outputs:
        for output in sorted(outputs, key=lambda item: item.alpha_score, reverse=True):
            lines.append(f"### {output.ticker}")
            lines.append("")
            evidence = list(getattr(output, "evidence", []) or [])
            if evidence:
                lines.append("| Metric | Company | Peer Median | Impact | Note |")
                lines.append("| --- | ---: | ---: | --- | --- |")
                for point in evidence:
                    lines.append(
                        f"| {_object_field(point, 'metric', '')} | "
                        f"{float(_object_field(point, 'value', 0.0)):.2f} | "
                        f"{float(_object_field(point, 'peer_median', 0.0)):.2f} | "
                        f"{_object_field(point, 'impact', '')} | "
                        f"{_object_field(point, 'note', '')} |"
                    )
            else:
                lines.append("- No peer-comparable factor evidence was captured for this run.")
            statement_age = getattr(output, "annual_statement_age_days", None)
            provenance = (
                f"Source: yfinance annual statements, fiscal period end {output.fiscal_period_end}"
            )
            if statement_age is not None:
                provenance += f" ({statement_age} days old at report date)"
            lines.append("")
            lines.append(provenance + ".")
            lines.append("")
    else:
        lines.append("- No fundamental outputs were generated.")

    lines.extend(
        [
            "",
            "## Runtime Model Readiness",
            "",
            f"- Model available: {has_model_signal}",
            f"- Model status: {evidence_context.get('model_status', 'unavailable')}",
            "- Recommendation mode: "
            + ("model-assisted" if has_model_signal else "deterministic-only"),
        ]
    )

    lines.extend(
        [
            "",
            "## Ownership and Flow Overlay",
            "",
            "| Ticker | Coverage Status | Filed Through | Promoter % | Pledged % | QoQ Holding Change | 30D Bulk/Block Flow | 90D Insider Flow |",
            "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    ownership_tickers = sorted(set(state.get("tickers", [])) | set(ownership_overlays))
    if ownership_tickers:
        for ticker in ownership_tickers:
            overlay = ownership_overlays.get(ticker)
            status = ownership_status.get(ticker)
            if status is None:
                status = "loaded" if overlay is not None else "unavailable:not_checked"

            def number(field: str, suffix: str = "") -> str:
                value = _object_field(overlay, field)
                return f"{float(value):.2f}{suffix}" if value is not None else "—"

            lines.append(
                f"| {ticker} | {status} | "
                f"{_object_field(overlay, 'latest_filing_date', None) or '—'} | "
                f"{number('promoter_pct', '%')} | {number('promoter_pledge_pct', '%')} | "
                f"{number('promoter_holding_change_qoq', ' pp')} | "
                f"{number('net_bulk_deal_flow_30d')} | {number('insider_net_buy_90d')} |"
            )
    else:
        lines.append("| — | unavailable:no_requested_tickers | — | — | — | — | — | — |")

    lines.extend(["", "Ownership Evidence Notes:"])
    if ownership_tickers:
        for ticker in ownership_tickers:
            overlay = ownership_overlays.get(ticker)
            overlay_diagnostics = list(_object_field(overlay, "diagnostics", []) or [])
            if overlay_diagnostics:
                lines.append(f"- {ticker}: {'; '.join(overlay_diagnostics)}")
            elif overlay is None:
                lines.append(
                    f"- {ticker}: no point-in-time ownership evidence was loaded; "
                    "ownership made no score adjustment."
                )
            else:
                lines.append(f"- {ticker}: filed ownership/flow evidence loaded.")
    else:
        lines.append("- Ownership coverage was not evaluated.")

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

    lines.extend(
        [
            "",
            "## Sentiment Source Coverage",
            "",
            "| Ticker | Status | Signals | Lookbacks (days) | Source Results |",
            "| --- | --- | ---: | --- | --- |",
        ]
    )
    sentiment_tickers = sorted(set(state.get("tickers", [])) | set(ingestion_status))
    if sentiment_tickers:
        for ticker in sentiment_tickers:
            status = ingestion_status.get(ticker, {}) or {}
            source_status = _object_field(status, "source_status", {}) or {}
            source_text = "; ".join(
                f"{source}={_object_field(detail, 'status', 'unknown')}"
                + (
                    f" ({_object_field(detail, 'reason', '')})"
                    if _object_field(detail, "reason", "")
                    else ""
                )
                for source, detail in sorted(source_status.items())
            ) or "not reported"
            attempts = _object_field(status, "attempted_lookbacks", []) or []
            lines.append(
                f"| {ticker} | {_object_field(status, 'status', 'not_checked')} | "
                f"{int(_object_field(status, 'count', 0) or 0)} | "
                f"{', '.join(str(item) for item in attempts) or '—'} | {source_text} |"
            )
    else:
        lines.append("| — | not_checked | 0 | — | not reported |")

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
                    url = _payload_field(payload, "canonical_url", "")
                    published = _payload_field(payload, "published_at", "")[:10]
                    citation = f" [{published}]({url})" if url else (f" [{published}]" if published else "")
                    lines.append(f"- {source}: {headline} — {body}{citation}")
            else:
                lines.append("- No source text payloads were provided for this ticker.")
            lines.append("")
    else:
        lines.append("- No sentiment outputs were generated.")

    lines.extend(["", "## Recent Company Developments", ""])
    lines.append(
        "_Context only — compiled from tracked news, not used in scoring._"
    )
    lines.append("")
    digest_tickers = [t for t in sorted(news_digest) if _object_field(news_digest[t], "has_items")]
    if digest_tickers:
        for ticker in digest_tickers:
            digest = news_digest[ticker]
            article_count = _object_field(digest, "article_count", 0)
            source_count = _object_field(digest, "source_count", 0)
            date_range = _object_field(digest, "date_range", "") or "recent window"
            window_days = _object_field(digest, "window_days", 0)
            lines.append(f"### {ticker}")
            lines.append("")
            lines.append(
                f"{article_count} tracked article(s) from {source_count} source(s) over the last "
                f"{window_days} days ({date_range})."
            )
            lines.append("")
            current_category = None
            for item in _object_field(digest, "items", []) or []:
                category_label = _object_field(item, "category_label", "")
                if category_label != current_category:
                    current_category = category_label
                    lines.append(f"**{category_label}**")
                    lines.append("")
                headline = _object_field(item, "headline", "")
                excerpt = _object_field(item, "excerpt", "")
                source = _object_field(item, "source", "")
                published = _object_field(item, "published_date", "")
                url = _object_field(item, "url", "")
                tag = "summary" if _object_field(item, "is_summary") else "excerpt"
                link = f"[{source}]({url})" if url else source
                lines.append(f"- **{headline}** — {link}, {published}")
                lines.append(f"  - _{tag}:_ {excerpt}")
            lines.append("")
    else:
        lines.append(
            "- No recent tracked news was available. Enable EXA ingestion or widen the "
            "digest lookback to populate this section."
        )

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
