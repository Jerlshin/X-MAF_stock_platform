"""Layered retail/analyst PDF renderer.

Retail pages are built from the deterministic presentation view. The analyst
audience receives the same retail pages followed by raw evidence and provenance.
"""

from __future__ import annotations

import html
import io
from pathlib import Path
from typing import Any, Callable

from investment_research.orchestration.reports.retail_view import (
    build_retail_report_view,
)
from investment_research.orchestration.reports.terminology import TERMS, format_metric_value, term_for
from investment_research.orchestration.reports.view_models import (
    CalloutView,
    RetailStockView,
    normalize_report_audience,
)


OKABE_ITO = {
    "blue": "#0072B2",
    "orange": "#E69F00",
    "green": "#009E73",
    "sky": "#56B4E9",
    "yellow": "#F0E442",
    "navy": "#1B365D",
    "grey": "#4B5563",
    "light": "#F5F7FA",
    "line": "#D5DCE5",
}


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


def _escape(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _sentiment_gauge(score: float | None, ticker: str) -> io.BytesIO | None:
    if score is None:
        return None
    from investment_research.orchestration.reports.pdf_report import _fig_to_png, _matplotlib

    resolved = max(-1.0, min(1.0, float(score)))
    plt = _matplotlib()
    fig, ax = plt.subplots(figsize=(6.6, 1.25))
    ax.barh(
        [0],
        [0.65],
        left=[-1.0],
        height=0.25,
        color=OKABE_ITO["orange"],
        alpha=0.72,
    )
    ax.barh(
        [0],
        [0.70],
        left=[-0.35],
        height=0.25,
        color="#DDE3EA",
    )
    ax.barh(
        [0],
        [0.65],
        left=[0.35],
        height=0.25,
        color=OKABE_ITO["green"],
        alpha=0.72,
    )
    ax.scatter([resolved], [0], s=85, color=OKABE_ITO["navy"], marker="D", zorder=5)
    ax.text(-0.98, -0.31, "Negative", fontsize=8, ha="left")
    ax.text(0.0, -0.31, "Neutral", fontsize=8, ha="center")
    ax.text(0.98, -0.31, "Positive", fontsize=8, ha="right")
    ax.text(resolved, 0.27, f"{resolved:+.2f}", fontsize=9, fontweight="bold", ha="center")
    ax.set_xlim(-1.05, 1.05)
    ax.set_ylim(-0.45, 0.45)
    ax.axis("off")
    ax.set_title(f"{ticker}: recent-news tone", fontsize=10, loc="left", pad=2)
    fig.tight_layout()
    return _fig_to_png(fig)


def _confidence_chart(
    evidence: float | None,
    agreement: float | None,
    ticker: str,
) -> io.BytesIO | None:
    values = [
        0.0 if evidence is None else max(0.0, min(1.0, evidence)),
        0.0 if agreement is None else max(0.0, min(1.0, agreement)),
    ]
    if evidence is None and agreement is None:
        return None
    from investment_research.orchestration.reports.pdf_report import _fig_to_png, _matplotlib

    plt = _matplotlib()
    fig, ax = plt.subplots(figsize=(6.6, 1.45))
    labels = ["Evidence available", "Signals agree"]
    colors = [OKABE_ITO["blue"], OKABE_ITO["green"]]
    ax.barh(labels, values, color=colors, height=0.42)
    for index, value in enumerate(values):
        ax.text(min(value + 0.025, 0.95), index, f"{value * 100:.0f}%", va="center", fontsize=8)
    ax.set_xlim(0, 1)
    ax.set_xticks([0, 0.5, 1.0], ["0%", "50%", "100%"])
    ax.tick_params(axis="both", labelsize=8)
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.grid(axis="x", alpha=0.16)
    ax.set_title(f"{ticker}: why confidence has limits", fontsize=10, loc="left")
    fig.tight_layout()
    return _fig_to_png(fig)


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def render_layered_pdf_report(
    state: dict[str, Any],
    path: str | Path,
    *,
    price_fetcher: Callable[[str, str, str], Any] | None = None,
    audience: str = "retail",
) -> Path:
    """Render the finalized layered report and return the written path."""

    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER, TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (
            HRFlowable,
            Image,
            KeepTogether,
            PageBreak,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )
    except ImportError as exc:  # pragma: no cover - environment dependent
        from investment_research.orchestration.reports.pdf_report import ReportDependencyError

        raise ReportDependencyError(
            "reportlab is required for PDF reports; install with `pip install reportlab`."
        ) from exc

    resolved_audience = normalize_report_audience(audience)
    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    body_font = "Helvetica"
    bold_font = "Helvetica-Bold"
    try:
        from matplotlib import font_manager
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont

        regular_path = font_manager.findfont(
            font_manager.FontProperties(family="DejaVu Sans"),
            fallback_to_default=True,
        )
        bold_path = font_manager.findfont(
            font_manager.FontProperties(family="DejaVu Sans", weight="bold"),
            fallback_to_default=True,
        )
        pdfmetrics.registerFont(TTFont("StockStartRetail", regular_path))
        pdfmetrics.registerFont(TTFont("StockStartRetail-Bold", bold_path))
        body_font = "StockStartRetail"
        bold_font = "StockStartRetail-Bold"
    except Exception:
        pass

    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "retail-body",
        parent=styles["BodyText"],
        fontName=body_font,
        fontSize=9.6,
        leading=13.2,
        textColor=colors.HexColor("#1F2937"),
        spaceAfter=3,
    )
    small = ParagraphStyle(
        "retail-small",
        parent=body,
        fontSize=7.8,
        leading=10.5,
        textColor=colors.HexColor("#5B6574"),
    )
    definition = ParagraphStyle(
        "retail-definition",
        parent=small,
        fontSize=7.7,
        leading=10.0,
        italic=True,
        textColor=colors.HexColor("#626D7C"),
    )
    h1 = ParagraphStyle(
        "retail-h1",
        parent=styles["Heading1"],
        fontName=bold_font,
        fontSize=19,
        leading=22,
        textColor=colors.HexColor(OKABE_ITO["navy"]),
        spaceAfter=5,
    )
    h2 = ParagraphStyle(
        "retail-h2",
        parent=styles["Heading2"],
        fontName=bold_font,
        fontSize=13.5,
        leading=17,
        textColor=colors.HexColor(OKABE_ITO["navy"]),
        spaceBefore=7,
        spaceAfter=4,
        keepWithNext=True,
    )
    h3 = ParagraphStyle(
        "retail-h3",
        parent=styles["Heading3"],
        fontName=bold_font,
        fontSize=10.5,
        leading=13,
        textColor=colors.HexColor("#26384B"),
        spaceBefore=5,
        spaceAfter=3,
        keepWithNext=True,
    )
    lead = ParagraphStyle(
        "retail-lead",
        parent=body,
        fontName=bold_font,
        fontSize=11,
        leading=15,
        textColor=colors.HexColor("#172B4D"),
    )
    centered = ParagraphStyle("retail-centered", parent=body, alignment=TA_CENTER)
    left = ParagraphStyle("retail-left", parent=body, alignment=TA_LEFT)

    from investment_research.orchestration.reports.pdf_report import (
        _chart_financial_trends,
        _chart_price_history,
        _fetch_price_frames,
    )

    view = build_retail_report_view(state)
    price_frames, window_label, price_notes = _fetch_price_frames(state, price_fetcher)
    outputs = list(state.get("fundamental_outputs", []) or [])
    outputs_by_ticker = {str(_field(item, "ticker", "")): item for item in outputs}
    snapshots = list(state.get("fundamental_snapshots", []) or [])
    snapshots_by_ticker = {str(_field(item, "ticker", "")): item for item in snapshots}
    recs = list(state.get("combined_recommendations", []) or [])
    recs_by_ticker = {str(_field(item, "ticker", "")): item for item in recs}

    def paragraph(value: Any, style: ParagraphStyle = body) -> Paragraph:
        return Paragraph(_escape(value), style)

    def rich(value: str, style: ParagraphStyle = body) -> Paragraph:
        return Paragraph(value, style)

    def image_flowable(buffer: io.BytesIO | None, width_mm: float) -> Image | None:
        if buffer is None:
            return None
        from reportlab.lib.utils import ImageReader

        reader = ImageReader(buffer)
        raw_width, raw_height = reader.getSize()
        buffer.seek(0)
        width = width_mm * mm
        height = width * raw_height / raw_width
        return Image(buffer, width=width, height=height)

    def callout(item: CalloutView, ticker: str | None = None) -> Table:
        palette = {
            "caution": ("#FFF5E5", OKABE_ITO["orange"]),
            "key": ("#EAF5FB", OKABE_ITO["blue"]),
            "positive": ("#E9F7F2", OKABE_ITO["green"]),
            "context": ("#F0F2F5", OKABE_ITO["grey"]),
        }
        background, marker = palette[item.kind]
        title = f"{ticker}: {item.title}" if ticker else item.title
        content = rich(
            f'<font color="{marker}"><b>{_escape(item.icon)} {_escape(title)}</b></font><br/>'
            f"{_escape(item.body)}",
            body,
        )
        table = Table([[content]], colWidths=[176 * mm], cornerRadii=[5, 5, 5, 5])
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor(background)),
                    ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor(marker)),
                    ("LINEBEFORE", (0, 0), (0, -1), 4, colors.HexColor(marker)),
                    ("LEFTPADDING", (0, 0), (-1, -1), 9),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 6),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]
            )
        )
        return table

    def no_data(title: str, message: str) -> Table:
        return callout(
            CalloutView(
                kind="context",
                icon="i",
                title=title,
                body=message,
            )
        )

    def simple_table(
        header: list[str],
        rows: list[list[Any]],
        widths: list[float] | None = None,
        *,
        font_size: float = 8.4,
    ) -> Table:
        data = [
            [
                rich(
                    f'<font color="#FFFFFF"><b>{_escape(value)}</b></font>',
                    small,
                )
                for value in header
            ]
        ]
        for row in rows:
            data.append(
                [
                    value if isinstance(value, Paragraph) else paragraph(value, small)
                    for value in row
                ]
            )
        table = Table(data, colWidths=widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("FONTNAME", (0, 0), (-1, -1), body_font),
                    ("FONTNAME", (0, 0), (-1, 0), bold_font),
                    ("FONTSIZE", (0, 0), (-1, -1), font_size),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(OKABE_ITO["blue"])),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F7F9FB")]),
                    ("LINEBELOW", (0, 0), (-1, -1), 0.35, colors.HexColor(OKABE_ITO["line"])),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        return table

    story: list[Any] = []

    overview_chunks = _chunks(view.stocks, 5) or [[]]
    for chunk_index, stock_chunk in enumerate(overview_chunks):
        if chunk_index:
            story.append(PageBreak())
        if chunk_index == 0:
            story.append(Paragraph("Stock Research - Simple Report", h1))
            story.append(
                paragraph(
                    "A plain-language view of the scores, the evidence behind them, and the limits of that evidence.",
                    lead,
                )
            )
            story.append(Spacer(1, 2 * mm))
            story.append(
                simple_table(
                    ["As of", "Investment plan", "Market", "Stocks", "Report"],
                    [[
                        view.as_of_date or "Not recorded",
                        view.horizon_label,
                        view.market or "Not recorded",
                        (
                            f"{len(view.stocks)} of {view.requested_count}"
                            if view.unavailable_stocks
                            else str(len(view.stocks))
                        ),
                        "Simple" if resolved_audience == "retail" else "Detailed analyst",
                    ]],
                    [30 * mm, 35 * mm, 30 * mm, 22 * mm, 59 * mm],
                )
            )
        else:
            story.append(Paragraph(f"Your run at a glance - continued {chunk_index + 1}", h1))

        story.append(Paragraph("The market backdrop", h2))
        story.append(
            callout(
                CalloutView(
                    kind="context",
                    icon="i",
                    title=view.market_label,
                    body=view.market_summary,
                )
            )
        )
        story.append(Paragraph("What the system found", h2))
        overview_rows: list[list[Any]] = []
        for stock in stock_chunk:
            main_point = stock.callouts[0].title if stock.callouts else stock.boundary_text
            overview_rows.append(
                [
                    rich(f"<b>{_escape(stock.ticker)}</b><br/><font color=\"#626D7C\">{_escape(stock.sector)}</font>", small),
                    stock.system_view,
                    f"{stock.score:.1f}",
                    stock.confidence_label,
                    main_point,
                ]
            )
        story.append(
            simple_table(
                ["Stock", "System view", "Score / 100", "How sure?", "Main point"],
                overview_rows,
                [34 * mm, 28 * mm, 20 * mm, 37 * mm, 57 * mm],
            )
        )
        if chunk_index == 0 and view.unavailable_stocks:
            # Kept out of the scored table above on purpose: a ticker with no
            # score must not be shown with a number a reader could mistake for
            # a verdict.
            story.append(Paragraph("Stocks we could not score", h2))
            story.append(
                simple_table(
                    ["Stock", "Why there is no score"],
                    [
                        [
                            rich(f"<b>{_escape(item.ticker)}</b>", small),
                            item.reason,
                        ]
                        for item in view.unavailable_stocks
                    ],
                    [34 * mm, 142 * mm],
                )
            )
            story.append(
                paragraph(
                    "These companies are listed here rather than in the table above "
                    "because no score was produced for them. A missing score is not "
                    "a low score, and says nothing about the company.",
                    small,
                )
            )

        if chunk_index == 0:
            run_callouts: list[tuple[str, CalloutView]] = []
            for stock in view.stocks:
                for item in stock.callouts:
                    run_callouts.append((stock.ticker, item))
                    if len(run_callouts) == 3:
                        break
                if len(run_callouts) == 3:
                    break
            if run_callouts:
                story.append(Paragraph("Important things to notice", h2))
                for ticker, item in run_callouts:
                    story.append(KeepTogether([callout(item, ticker), Spacer(1, 1.4 * mm)]))
            story.append(Paragraph("How to read this report", h2))
            story.append(
                rich(
                    "1. <b>Score</b> is the system's 0 to 100 comparison, not a guaranteed return.<br/>"
                    "2. <b>Confidence</b> describes data completeness and agreement, not forecast accuracy.<br/>"
                    "3. Start with the caution boxes, then use the linked evidence to check the claims.",
                    body,
                )
            )
            story.append(
                paragraph(
                    f"The run contains {view.source_count} directly tracked source items. "
                    + (
                        "The detailed evidence appendix follows the simple report."
                        if resolved_audience == "analyst"
                        else "Choose the detailed analyst report to include all raw evidence and diagnostics."
                    ),
                    small,
                )
            )

    for stock in view.stocks:
        output = outputs_by_ticker.get(stock.ticker)
        snapshot = snapshots_by_ticker.get(stock.ticker)
        story.append(PageBreak())
        story.append(Paragraph(stock.ticker, h1))
        story.append(
            paragraph(
                f"{stock.sector} - {stock.industry} - {stock.peer_note}",
                small,
            )
        )
        story.append(HRFlowable(width="100%", thickness=1.1, color=colors.HexColor(OKABE_ITO["blue"])))
        story.append(Spacer(1, 1.5 * mm))
        story.append(
            callout(
                CalloutView(
                    kind="key",
                    icon="i",
                    title=f"{stock.system_view} - {stock.score_text}",
                    body=stock.summary,
                )
            )
        )
        for item in stock.callouts[:2]:
            story.append(Spacer(1, 1.4 * mm))
            story.append(callout(item))

        story.append(Paragraph("1. What is this company and how has its price moved?", h2))
        story.append(
            paragraph(
                f"The available company profile identifies the business as {stock.industry} "
                f"within {stock.sector}. No unsourced company description has been added.",
                body,
            )
        )
        price_chart = image_flowable(
            _chart_price_history(price_frames.get(stock.ticker), stock.ticker, window_label),
            157,
        )
        if price_chart is not None:
            story.append(price_chart)
        else:
            story.append(
                no_data(
                    "Price history not available",
                    "The report could not load enough price history for the selected investment plan.",
                )
            )

        story.append(Paragraph("2. Is the business financially healthy?", h2))
        story.append(paragraph(stock.statement_note, small))
        if stock.metrics:
            metric_rows: list[list[Any]] = []
            for metric in stock.metrics:
                marker = "+" if metric.impact == "positive" else "!" if metric.impact == "negative" else "i"
                color = (
                    OKABE_ITO["green"]
                    if metric.impact == "positive"
                    else OKABE_ITO["orange"]
                    if metric.impact == "negative"
                    else OKABE_ITO["grey"]
                )
                metric_rows.append(
                    [
                        rich(
                            f'<font color="{color}"><b>{marker} {_escape(metric.plain_name)}</b></font><br/>'
                            f'<font color="#626D7C">{_escape(metric.technical_name)}</font>',
                            small,
                        ),
                        rich(f"<b>{_escape(metric.value)}</b>", body),
                        paragraph(metric.meaning, definition),
                        paragraph(metric.peer_text, small),
                    ]
                )
            story.append(
                simple_table(
                    ["What it measures", "Company", "Plain meaning", "Compared with peers"],
                    metric_rows,
                    [45 * mm, 25 * mm, 55 * mm, 51 * mm],
                    font_size=7.8,
                )
            )
        else:
            story.append(
                no_data(
                    "Financial-health measures unavailable",
                    "The report did not receive enough comparable company measures for a fair summary.",
                )
            )

        story.append(PageBreak())
        story.append(Paragraph(f"{stock.ticker} - evidence, score and uncertainty", h1))
        story.append(Paragraph("3. What is recent news saying?", h2))
        sentiment_chart = image_flowable(_sentiment_gauge(stock.sentiment_score, stock.ticker), 130)
        if sentiment_chart is not None:
            story.append(sentiment_chart)
            story.append(paragraph(stock.sentiment_explanation, small))
        else:
            story.append(
                no_data(
                    "Not enough recent news evidence",
                    stock.sentiment_explanation,
                )
            )
        if stock.news_points:
            for point in stock.news_points:
                story.append(paragraph(f"- {point}", body))
        elif stock.sentiment_score is not None:
            story.append(
                paragraph(
                    "A score was available, but no reliable plain-language driver was captured.",
                    small,
                )
            )

        story.append(Paragraph("Sources you can open", h3))
        if stock.source_links:
            for source in stock.source_links[:4]:
                label = f"{source.title} - {source.source}"
                if source.published:
                    label += f", {source.published}"
                story.append(
                    rich(
                        f'- <link href="{_escape(source.url)}" color="{OKABE_ITO["blue"]}">'
                        f"{_escape(label)}</link>",
                        small,
                    )
                )
        else:
            story.append(paragraph("No directly linked source item was captured for this stock.", small))

        story.append(Paragraph("4. How did the score reach this number?", h2))
        if stock.score_steps:
            score_rows = []
            for step in stock.score_steps:
                sign = "+" if step.points > 0 else ""
                score_rows.append(
                    [
                        step.label,
                        f"{sign}{step.points:.1f}",
                        step.explanation,
                    ]
                )
            story.append(
                simple_table(
                    ["Score step", "Points", "Why it is included"],
                    score_rows,
                    [48 * mm, 22 * mm, 106 * mm],
                )
            )
            story.append(
                paragraph(
                    f"The printed steps reconcile to the final score of {stock.score:.1f} out of 100.",
                    small,
                )
            )
        else:
            story.append(no_data("Score steps unavailable", "The final score could not be broken into printed steps."))

        story.append(Paragraph("5. How sure are we, and what could change?", h2))
        confidence = image_flowable(
            _confidence_chart(
                stock.evidence_sufficiency,
                stock.signal_agreement,
                stock.ticker,
            ),
            130,
        )
        if confidence is not None:
            story.append(confidence)
        story.append(paragraph(stock.confidence_explanation, body))
        story.append(
            callout(
                CalloutView(
                    kind="context",
                    icon="i",
                    title="Score category distance",
                    body=stock.boundary_text,
                )
            )
        )
        if stock.caution_points:
            story.append(Paragraph("Other caution points", h3))
            for warning in stock.caution_points:
                story.append(paragraph(f"- {warning}", small))
        story.append(Spacer(1, 1.5 * mm))
        story.append(
            paragraph(
                "Research and information only. This is a system-generated view, not personalised investment advice.",
                definition,
            )
        )

    if resolved_audience == "analyst":
        story.append(PageBreak())
        story.append(Paragraph("Detailed Evidence Appendix", h1))
        story.append(
            paragraph(
                "This appendix preserves technical evidence, raw status fields, diagnostics and source provenance "
                "for analyst review. Internal identifiers appear here intentionally.",
                body,
            )
        )
        regime = state.get("regime_output")
        story.append(Paragraph("Raw market regime", h2))
        if regime is not None:
            story.append(
                simple_table(
                    ["Overall", "Equity", "Volatility", "Rates", "Macro", "Coverage"],
                    [[
                        _field(regime, "overall_regime", "UNKNOWN"),
                        _field(regime, "equity_trend_regime", "UNKNOWN"),
                        _field(regime, "volatility_regime", "UNKNOWN"),
                        _field(regime, "rate_regime", "UNKNOWN"),
                        _field(regime, "macro_growth_regime", "UNKNOWN"),
                        f"{(_number(_field(regime, 'subregime_coverage')) or 0.0):.2f}",
                    ]],
                    [28 * mm, 30 * mm, 30 * mm, 28 * mm, 30 * mm, 30 * mm],
                )
            )
            for driver in list(_field(regime, "drivers", []) or []):
                story.append(paragraph(f"- {driver}", small))
        else:
            story.append(paragraph("No regime output was generated.", small))

        if view.unavailable_stocks:
            story.append(Paragraph("Requested but not scored", h2))
            story.append(
                simple_table(
                    ["Stock", "Plain reason", "Raw status / error"],
                    [
                        [item.ticker, item.reason, item.detail or "No status recorded"]
                        for item in view.unavailable_stocks
                    ],
                    [30 * mm, 73 * mm, 73 * mm],
                )
            )

        for stock in view.stocks:
            output = outputs_by_ticker.get(stock.ticker)
            snapshot = snapshots_by_ticker.get(stock.ticker)
            rec = recs_by_ticker.get(stock.ticker)
            story.append(PageBreak())
            story.append(Paragraph(f"{stock.ticker} - raw evidence", h1))

            key_metrics = dict(_field(output, "key_metrics", {}) or {})
            story.append(Paragraph("All key metrics", h2))
            metric_rows = []
            for key, value in sorted(key_metrics.items()):
                term = term_for(str(key))
                metric_rows.append(
                    [
                        key,
                        term.technical_name if term else str(key),
                        format_metric_value(term, value) if term else str(value),
                    ]
                )
            if metric_rows:
                story.append(
                    simple_table(
                        ["Internal key", "Technical label", "Value"],
                        metric_rows,
                        [55 * mm, 78 * mm, 43 * mm],
                    )
                )
            else:
                story.append(paragraph("No key metrics were captured.", small))

            evidence = list(_field(output, "evidence", []) or [])
            story.append(Paragraph("Peer-comparison evidence", h2))
            if evidence:
                story.append(
                    simple_table(
                        ["Metric", "Company", "Peer median", "Impact", "Note"],
                        [
                            [
                                _field(point, "metric", ""),
                                str(_field(point, "value", "")),
                                str(_field(point, "peer_median", "")),
                                _field(point, "impact", ""),
                                _field(point, "note", ""),
                            ]
                            for point in evidence
                        ],
                        [42 * mm, 25 * mm, 27 * mm, 25 * mm, 57 * mm],
                    )
                )
            else:
                story.append(paragraph("No peer-comparison evidence was captured.", small))

            derived = dict(_field(snapshot, "derived_metrics", {}) or {})
            currency = str(_field(output, "currency", "") or _field(snapshot, "currency", ""))
            financial_chart = image_flowable(
                _chart_financial_trends(derived, stock.ticker, currency),
                155,
            )
            if financial_chart is not None:
                story.append(Paragraph("Annual financial trends", h2))
                story.append(financial_chart)

            story.append(Paragraph("Raw score contributions", h2))
            contributions = list(_field(rec, "score_contributions", []) or [])
            if contributions:
                story.append(
                    simple_table(
                        ["Key", "Category", "Points", "Raw reason"],
                        [
                            [
                                _field(item, "key", ""),
                                _field(item, "category", ""),
                                f"{(_number(_field(item, 'points')) or 0.0):+.2f}",
                                _field(item, "reason", ""),
                            ]
                            for item in contributions
                        ],
                        [42 * mm, 28 * mm, 22 * mm, 84 * mm],
                    )
                )

            assessment = _field(rec, "confidence_assessment")
            story.append(Paragraph("Raw confidence components", h2))
            components = list(_field(assessment, "components", []) or [])
            if components:
                story.append(
                    simple_table(
                        ["Key", "Weight", "Score", "Status", "Reason"],
                        [
                        [
                            _field(item, "key") or _field(item, "label", ""),
                            str(_field(item, "weight", "")),
                            str(_field(item, "score", "")),
                            _field(item, "status", ""),
                                _field(item, "reason", ""),
                            ]
                            for item in components
                        ],
                        [36 * mm, 20 * mm, 20 * mm, 38 * mm, 62 * mm],
                    )
                )

            story.append(Paragraph("Source material and references", h2))
            source_rows: list[list[Any]] = []
            seen_urls: set[str] = set()
            for payload in list((state.get("text_corpus_stream", {}) or {}).get(stock.ticker, []) or []):
                url = str(_field(payload, "canonical_url", "") or "")
                title = str(_field(payload, "title") or _field(payload, "headline") or "Untitled")
                source = str(_field(payload, "source_name") or _field(payload, "source") or "unknown")
                published = str(_field(payload, "published_at", "") or "")[:10]
                if url:
                    seen_urls.add(url)
                    linked_title = rich(
                        f'<link href="{_escape(url)}" color="{OKABE_ITO["blue"]}">{_escape(title)}</link>',
                        small,
                    )
                else:
                    linked_title = paragraph(title, small)
                source_rows.append([source, published, linked_title, url])
            digest = (state.get("news_digest", {}) or {}).get(stock.ticker)
            for item in list(_field(digest, "items", []) or []):
                url = str(_field(item, "url", "") or "")
                if url and url in seen_urls:
                    continue
                if url:
                    seen_urls.add(url)
                title = str(_field(item, "headline", "") or "Untitled")
                linked_title = (
                    rich(
                        f'<link href="{_escape(url)}" color="{OKABE_ITO["blue"]}">{_escape(title)}</link>',
                        small,
                    )
                    if url
                    else paragraph(title, small)
                )
                source_rows.append(
                    [
                        _field(item, "source", ""),
                        _field(item, "published_date", ""),
                        linked_title,
                        url,
                    ]
                )
            if source_rows:
                story.append(
                    simple_table(
                        ["Source", "Published", "Title", "URL"],
                        source_rows,
                        [28 * mm, 25 * mm, 77 * mm, 46 * mm],
                        font_size=7.2,
                    )
                )
            else:
                story.append(paragraph("No source material was captured for this stock.", small))

        story.append(PageBreak())
        story.append(Paragraph("Terminology and Methodology", h1))
        glossary_rows = [
            [
                term.technical_name,
                term.plain_name,
                term.meaning,
                f"{term.interpretation} {term.caveat}",
            ]
            for term in TERMS.values()
        ]
        story.append(
            simple_table(
                ["Technical term", "Plain name", "Meaning", "How to read it"],
                glossary_rows,
                [38 * mm, 42 * mm, 48 * mm, 48 * mm],
                font_size=7.1,
            )
        )
        story.append(Paragraph("Run diagnostics", h2))
        diagnostics = [*list(state.get("diagnostics", []) or []), *price_notes]
        if diagnostics:
            for item in diagnostics:
                story.append(paragraph(f"- {item}", small))
        else:
            story.append(paragraph("No diagnostics were recorded.", small))
        errors = state.get("errors", {}) or {}
        if errors:
            story.append(Paragraph("Errors", h2))
            for ticker, messages in errors.items():
                for message in messages:
                    story.append(paragraph(f"- {ticker}: {message}", small))
        story.append(Paragraph("Method and disclaimer", h2))
        story.append(
            paragraph(
                "The combined score is the bounded sum of printed contributions. Confidence describes "
                "evidence sufficiency and signal agreement; it is not a calibrated forecast probability. "
                "This document is generated for research and information only and is not investment advice.",
                body,
            )
        )

    def footer(canvas, document) -> None:
        canvas.saveState()
        canvas.setFont(body_font, 6.8)
        canvas.setFillColor(colors.HexColor("#667085"))
        canvas.drawString(14 * mm, 7 * mm, "Research only - not investment advice")
        canvas.drawRightString(
            A4[0] - 14 * mm,
            7 * mm,
            f"{view.run_id or 'StockStartAI'}  |  Page {document.page}",
        )
        canvas.restoreState()

    document = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=14 * mm,
        title=f"StockStartAI {resolved_audience.title()} Report {view.run_id}",
        author="StockStartAI",
    )
    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return output_path
