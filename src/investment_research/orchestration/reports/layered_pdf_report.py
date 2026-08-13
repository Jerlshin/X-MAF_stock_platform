"""Layered retail/analyst PDF renderer.

Retail pages are built from the deterministic presentation view. The analyst
audience receives the same retail pages followed by raw evidence and provenance.
"""

from __future__ import annotations

import html
import io
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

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


def _clip_text(value: Any, limit: int = 240) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)].rstrip() + "…"


def _is_http_url(value: Any) -> bool:
    parsed = urlparse(str(value or "").strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def _display_scalar(value: Any) -> str:
    number = _number(value)
    if number is not None:
        return f"{number:.4f}".rstrip("0").rstrip(".")
    return str(value or "Not available")


def _display_evidence_value(metric_name: Any, value: Any) -> str:
    term = term_for(str(metric_name or ""))
    return format_metric_value(term, value) if term else _display_scalar(value)


def _display_percent(value: Any) -> str:
    number = _number(value)
    return "Not available" if number is None else f"{number * 100:+.1f}%"


def _display_amount(value: Any, currency: str = "") -> str:
    number = _number(value)
    if number is None:
        return "Not available"
    magnitude = abs(number)
    if magnitude >= 1_000_000_000_000:
        rendered = f"{number / 1_000_000_000_000:.2f}tn"
    elif magnitude >= 1_000_000_000:
        rendered = f"{number / 1_000_000_000:.2f}bn"
    elif magnitude >= 1_000_000:
        rendered = f"{number / 1_000_000:.2f}m"
    else:
        rendered = f"{number:,.2f}"
    return f"{currency} {rendered}".strip()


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

    price_frames, window_label, price_notes = _fetch_price_frames(state, price_fetcher)
    view_state = dict(state)
    view_state["price_frames"] = price_frames
    view = build_retail_report_view(view_state)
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
                ["Stock", "Score band", "Score / 100", "Evidence", "Main point"],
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
            if view.view_version != "retail-view-v6":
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
                    "1. <b>Score</b> is a relative 0 to 100 comparison, not a guaranteed return or fair-value estimate.<br/>"
                    "2. <b>Evidence</b> describes data completeness and signal agreement, not forecast accuracy.<br/>"
                    + (
                        "3. <b>Valuation</b> is a separate view; section badges show what is available or missing."
                        if view.view_version == "retail-view-v6"
                        else "3. Start with the caution boxes, then use the linked evidence to check the claims."
                    ),
                    body,
                )
            )
            if view.view_version != "retail-view-v6":
                story.append(
                    paragraph(
                        f"The run screened {view.sources_screened} source items; "
                        f"{view.sources_used} were used by scored sentiment modalities. "
                        + (
                            "The detailed evidence appendix follows the simple report."
                            if resolved_audience == "analyst"
                            else "Choose the detailed analyst report to include all raw evidence and diagnostics."
                        ),
                        small,
                    )
                )
            story.append(paragraph(view.method_disclosure, definition))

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

        analysis = stock.long_term_analysis
        if analysis is not None:
            currency = str(_field(snapshot, "currency", "") or "")
            thesis = analysis.thesis
            valuation = stock.valuation
            story.append(Paragraph("1. Research score, valuation verdict and thesis", h2))
            story.append(Spacer(1, 1.5 * mm))
            story.append(
                callout(
                    CalloutView(
                        kind="context",
                        icon="i",
                        title=(
                            f"{valuation.verdict} - separate valuation view"
                            if valuation is not None
                            else "Valuation unavailable"
                        ),
                        body=thesis.one_line_thesis,
                    )
                )
            )

            story.append(Paragraph("2. Business, revenue mix, price and benchmark", h2))
            profile = stock.business_profile
            story.append(paragraph(_clip_text(profile.description, 560), body))
            if profile.description_source:
                story.append(paragraph(
                    f"Profile source: {profile.description_source}; observed {profile.description_period or 'date unavailable'}.",
                    definition,
                ))
            if profile.revenue_mix:
                story.append(simple_table(
                    ["Segment", "Revenue", "Share", "Period and source"],
                    [[
                        row.segment,
                        _display_amount(row.revenue, currency),
                        _display_percent(row.share),
                        f"{row.period or 'Period unavailable'} - {row.source or 'Source unavailable'}",
                    ] for row in profile.revenue_mix[:6]],
                    [45 * mm, 35 * mm, 25 * mm, 71 * mm],
                    font_size=7.2,
                ))
            elif profile.revenue_mix_note:
                story.append(paragraph(profile.revenue_mix_note, small))
            facts = stock.price_facts
            story.append(simple_table(
                ["As of", "Last price", "52-week range", "Market cap", "5y drawdown"],
                [[
                    facts.as_of_date or "Not available",
                    _display_amount(facts.last_price, currency),
                    f"{_display_amount(facts.fifty_two_week_low)} to {_display_amount(facts.fifty_two_week_high)}",
                    _display_amount(facts.market_cap, currency),
                    _display_percent(facts.drawdown_from_five_year_high),
                ]],
                [27 * mm, 31 * mm, 48 * mm, 39 * mm, 31 * mm],
                font_size=7.2,
            ))
            story.append(simple_table(
                ["Horizon", "Company", "Nifty 50", "Excess"],
                [["1 year", _display_percent(facts.return_1y), _display_percent(facts.benchmark_return_1y), _display_percent(facts.excess_return_1y)],
                 ["3 years", _display_percent(facts.return_3y), _display_percent(facts.benchmark_return_3y), _display_percent(facts.excess_return_3y)],
                 ["5 years", _display_percent(facts.return_5y), _display_percent(facts.benchmark_return_5y), _display_percent(facts.excess_return_5y)]],
                [44 * mm, 44 * mm, 44 * mm, 44 * mm],
                font_size=7.2,
            ))
            story.append(paragraph(f"Basis: {facts.return_kind}. {facts.note}".strip(), definition))
            moat = analysis.moat_proxy
            story.append(Paragraph("3. Industry position and quantitative moat proxy", h2))
            if moat.components:
                story.append(callout(CalloutView(
                    kind="context", icon="i", title=moat.label,
                    body=f"Proxy score: {moat.score if moat.score is not None else 'unavailable'}. {moat.note}",
                )))
                story.append(simple_table(
                    ["Component", "Value", "Assessment", "Evidence"],
                    [[
                        component.label,
                        (_display_percent(component.value) if component.unit == "percent" else _display_scalar(component.value)),
                        component.assessment,
                        f"{component.periods} annual periods; {'scored' if component.scored else 'context only'}.",
                    ] for component in moat.components],
                    [42 * mm, 27 * mm, 36 * mm, 71 * mm],
                    font_size=6.8,
                ))
            else:
                story.append(no_data("Moat proxy unavailable", moat.note))

            story.append(Paragraph(f"{stock.ticker} - capital, financials and valuation", h1))
            story.append(Paragraph("4. Returns on capital and reinvestment", h2))
            capital = stock.capital_returns
            if capital is None or capital.status in {"insufficient", "not_applicable"}:
                story.append(no_data(
                    "Capital-returns analysis unavailable",
                    " ".join(capital.notes) if capital is not None else "The analysis was not enabled.",
                ))
            else:
                story.append(simple_table(
                    ["ROIC average", "Stability", "WACC range", "ROIC-WACC spread", "Reinvestment", "Sustainable growth"],
                    [[
                        _display_percent(capital.roic_average),
                        f"{capital.stability_label} ({capital.roic_years} years)",
                        f"{_display_percent(capital.wacc_low)} to {_display_percent(capital.wacc_high)}",
                        f"{_display_percent(capital.roic_wacc_spread_low)} to {_display_percent(capital.roic_wacc_spread_high)}",
                        _display_percent(capital.reinvestment_rate),
                        _display_percent(capital.implied_sustainable_growth),
                    ]],
                    [28 * mm, 32 * mm, 31 * mm, 33 * mm, 26 * mm, 26 * mm],
                    font_size=6.7,
                ))
                allocation = capital.capital_allocation
                story.append(simple_table(
                    ["5y capex", "Acquisitions", "Dividends", "Buybacks", "Issuance", "Debt reduction"],
                    [[_display_amount(allocation.capex), _display_amount(allocation.acquisitions),
                      _display_amount(allocation.dividends), _display_amount(allocation.buybacks),
                      _display_amount(allocation.issuance), _display_amount(allocation.debt_reduction)]],
                    [30 * mm, 29 * mm, 29 * mm, 29 * mm, 29 * mm, 30 * mm],
                    font_size=6.7,
                ))

            story.append(Paragraph("5. Financial health and annual trends", h2))
            if stock.metrics:
                story.append(simple_table(
                    ["Measure", "Company", "Peer/health context"],
                    [[metric.plain_name, metric.value,
                      _clip_text(" ".join(part for part in (metric.peer_text, metric.absolute_health_note, metric.plausibility_note) if part), 150)]
                     for metric in stock.metrics[:5]],
                    [44 * mm, 28 * mm, 104 * mm],
                    font_size=6.8,
                ))
            trends = stock.financial_trends
            if trends.rows:
                story.append(simple_table(
                    ["Year", "Revenue", "Op. margin", "Net income", "FCF", "Debt/equity", "ROE"],
                    [[row.period[:4], _display_amount(row.revenue), _display_percent(row.operating_margin),
                      _display_amount(row.net_income), _display_amount(row.free_cash_flow),
                      _display_scalar(row.debt_to_equity), _display_percent(row.roe)]
                     for row in trends.rows],
                    [14 * mm, 31 * mm, 23 * mm, 29 * mm, 27 * mm, 24 * mm, 28 * mm],
                    font_size=6.3,
                ))
                story.append(paragraph(
                    f"Currency: {trends.currency or 'not recorded'}; source: {trends.source or 'stored annual statements'}. {trends.note}",
                    definition,
                ))

            story.append(Paragraph("6. Valuation and sensitivities", h2))
            if valuation is None or valuation.status != "available":
                story.append(no_data(
                    "Valuation unavailable",
                    " ".join(valuation.notes) if valuation is not None else "Valuation was not enabled.",
                ))
            else:
                story.append(callout(CalloutView(
                    kind="context", icon="i", title=valuation.verdict,
                    body=(
                        f"Current price {_display_amount(valuation.current_price, currency)}; fair-value range "
                        f"{_display_amount(valuation.fair_value_low, currency)} to "
                        f"{_display_amount(valuation.fair_value_high, currency)} as of {valuation.as_of_date}."
                    ),
                )))
                story.append(simple_table(
                    ["Scenario", "Growth", "Discount", "Terminal", "FCF basis", "Fair value/share"],
                    [[scenario.name.title(), _display_percent(scenario.growth_rate),
                      _display_percent(scenario.discount_rate), _display_percent(scenario.terminal_growth_rate),
                      f"{scenario.cash_flow_multiplier:.2f}x", _display_amount(scenario.fair_value_per_share, currency)]
                     for scenario in valuation.scenarios],
                    [25 * mm, 27 * mm, 30 * mm, 31 * mm, 31 * mm, 32 * mm],
                    font_size=6.7,
                ))
                story.append(simple_table(
                    [
                        "Discount / growth",
                        *[
                            _display_percent(growth)
                            for growth in sorted({point.growth_rate for point in valuation.sensitivity})
                        ],
                    ],
                    [[
                        _display_percent(discount),
                        *[
                            _display_amount(
                                next(
                                    point.fair_value_per_share
                                    for point in valuation.sensitivity
                                    if point.discount_rate == discount and point.growth_rate == growth
                                ),
                                currency,
                            )
                            for growth in sorted({point.growth_rate for point in valuation.sensitivity})
                        ],
                    ] for discount in sorted({point.discount_rate for point in valuation.sensitivity})],
                    [44 * mm, 44 * mm, 44 * mm, 44 * mm],
                    font_size=6.4,
                ))
                for note in valuation.notes:
                    story.append(paragraph(note, definition))

            story.append(Paragraph(f"{stock.ticker} - thesis, governance and evidence", h1))
            story.append(Paragraph("7. Thesis-breaking risks and governance", h2))
            if thesis.drivers:
                story.append(simple_table(
                    ["Measurable driver", "Current", "Base condition", "Bear / falsifier condition"],
                    [[driver.label,
                      (_display_percent(driver.current_value) if driver.unit == "percent" else _display_scalar(driver.current_value)),
                      driver.base_condition, driver.bear_condition]
                     for driver in thesis.drivers],
                    [36 * mm, 25 * mm, 58 * mm, 57 * mm],
                    font_size=6.7,
                ))
            story.append(Paragraph("Bull, base and bear cases", h3))
            story.append(simple_table(
                ["Case", "Measurable conditions", "Fair value/share"],
                [[scenario.name.title(), _clip_text(" ".join(scenario.measurable_conditions) or "Unavailable", 260),
                  _display_amount(scenario.fair_value_per_share, currency)]
                 for scenario in thesis.scenarios],
                [24 * mm, 119 * mm, 33 * mm],
                font_size=6.6,
            ))
            if thesis.falsifiers:
                story.append(Paragraph("What would prove the thesis wrong", h3))
                for item in thesis.falsifiers:
                    story.append(paragraph(f"- {item}", small))
            governance = analysis.governance
            story.append(Paragraph("Filed governance and ownership evidence", h3))
            if governance.status == "unavailable":
                story.append(no_data("Governance evidence unavailable", " ".join(governance.notes)))
            else:
                def pp(value: Any) -> str:
                    parsed = _number(value)
                    return "Not available" if parsed is None else f"{parsed:+.1f}%"
                story.append(simple_table(
                    ["Promoter holding", "QoQ change", "Promoter pledge", "Pledge change", "Pledge risk", "Filed period"],
                    [[pp(governance.promoter_holding), pp(governance.promoter_holding_change_qoq),
                      pp(governance.promoter_pledge), pp(governance.promoter_pledge_change_qoq),
                      governance.pledge_risk, governance.as_of_date or "Not available"]],
                    [29 * mm, 27 * mm, 29 * mm, 27 * mm, 27 * mm, 37 * mm],
                    font_size=6.7,
                ))
                story.append(paragraph(
                    f"Bulk/block deals (30d): {governance.bulk_deal_count_30d}; "
                    f"filed insider transactions (90d): {governance.insider_transaction_count_90d}. "
                    f"Related-party transactions: {governance.related_party_transactions_status}",
                    small,
                ))
                for note in governance.notes:
                    story.append(paragraph(note, definition))
                for url in governance.source_urls:
                    story.append(rich(
                        f'- <link href="{_escape(url)}" color="{OKABE_ITO["blue"]}">{_escape(url)}</link>',
                        definition,
                    ))

            story.append(Paragraph("8. Recent developments", h2))
            story.append(paragraph(stock.recent_developments_note, definition))
            if stock.recent_developments:
                for item in stock.recent_developments[:2]:
                    title = f"{item.category}: {item.headline}"
                    story.append(
                        rich(f'<link href="{_escape(item.url)}" color="{OKABE_ITO["blue"]}"><b>{_escape(title)}</b></link>', small)
                        if item.url else paragraph(title, small)
                    )
                    story.append(paragraph(
                        f"{_clip_text(item.summary, 180)} ({item.source}, {item.published or 'date unavailable'})",
                        small,
                    ))
            else:
                story.append(no_data("Recent developments unavailable", stock.sentiment_explanation))

            story.append(Paragraph("9. Score and evidence reconciliation", h2))
            if stock.score_steps:
                story.append(simple_table(
                    ["Score step", "Points", "Why included"],
                    [[step.label, f"{step.points:+.1f}", step.explanation] for step in stock.score_steps],
                    [48 * mm, 22 * mm, 106 * mm],
                    font_size=6.8,
                ))
            story.append(simple_table(
                ["Section", "Evidence status", "As of", "Source / limitation"],
                [[section.title, section.status.replace("_", " ").title(), section.as_of_date or "Not available",
                  section.source or "Not available"]
                 for section in analysis.section_evidence],
                [43 * mm, 28 * mm, 28 * mm, 77 * mm],
                font_size=6.2,
            ))

            story.append(Paragraph("10. Sources and disclosures", h2))
            story.append(paragraph(
                f"Policy versions: {analysis.policy_version}; capital-returns-v1; valuation-v1; "
                "fundamental-rank-v3; confidence-v2.",
                small,
            ))
            story.append(paragraph(
                "Research only - not personalised investment advice or a guarantee of returns.",
                definition,
            ))
            continue

        story.append(Paragraph("1. What is this company and how has its price moved?", h2))
        profile = stock.business_profile
        if profile.availability_status == "unavailable":
            story.append(
                paragraph(
                    "Business description and numeric revenue mix were not available from the stored sources.",
                    body,
                )
            )
        else:
            story.append(paragraph(profile.description, body))
        if profile.description_source:
            story.append(
                paragraph(
                    f"Profile source: {profile.description_source}; observed {profile.description_period or 'date unavailable'}.",
                    definition,
                )
            )
        if profile.revenue_mix:
            story.append(Paragraph("Sourced revenue mix", h3))
            story.append(
                simple_table(
                    ["Segment", "Revenue", "Share", "Period and source"],
                    [
                        [
                            row.segment,
                            _display_amount(row.revenue, str(_field(snapshot, "currency", ""))),
                            _display_percent(row.share),
                            f"{row.period or 'Period unavailable'} - {row.source or 'Source unavailable'}",
                        ]
                        for row in profile.revenue_mix[:8]
                    ],
                    [45 * mm, 35 * mm, 25 * mm, 71 * mm],
                    font_size=7.5,
                )
            )
        elif profile.revenue_mix_note and profile.availability_status != "unavailable":
            story.append(paragraph(profile.revenue_mix_note, small))

        facts = stock.price_facts
        story.append(Paragraph("Price and Nifty 50 facts", h3))
        story.append(
            simple_table(
                ["As of", "Last price", "52-week close range", "Market cap", "Five-year drawdown"],
                [[
                    facts.as_of_date or "Not available",
                    _display_amount(facts.last_price, str(_field(snapshot, "currency", ""))),
                    (
                        f"{_display_amount(facts.fifty_two_week_low)} to "
                        f"{_display_amount(facts.fifty_two_week_high)}"
                    ),
                    _display_amount(facts.market_cap, str(_field(snapshot, "currency", ""))),
                    _display_percent(facts.drawdown_from_five_year_high),
                ]],
                [27 * mm, 31 * mm, 48 * mm, 39 * mm, 31 * mm],
                font_size=7.5,
            )
        )
        story.append(
            simple_table(
                ["Horizon", "Company", "Nifty 50", "Excess"],
                [
                    ["1 year", _display_percent(facts.return_1y), _display_percent(facts.benchmark_return_1y), _display_percent(facts.excess_return_1y)],
                    ["3 years", _display_percent(facts.return_3y), _display_percent(facts.benchmark_return_3y), _display_percent(facts.excess_return_3y)],
                    ["5 years", _display_percent(facts.return_5y), _display_percent(facts.benchmark_return_5y), _display_percent(facts.excess_return_5y)],
                ],
                [44 * mm, 44 * mm, 44 * mm, 44 * mm],
                font_size=7.5,
            )
        )
        story.append(
            paragraph(
                f"Basis: {facts.return_kind}. {facts.note}".strip(),
                definition,
            )
        )
        price_chart = image_flowable(
            _chart_price_history(price_frames.get(stock.ticker), stock.ticker, window_label),
            50,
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
                        paragraph(f"{metric.meaning} {metric.interpretation}", definition),
                        paragraph(
                            " ".join(
                                part
                                for part in (
                                    metric.peer_text,
                                    metric.absolute_health_note,
                                    metric.plausibility_note,
                                )
                                if part
                            ),
                            small,
                        ),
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
        story.append(Paragraph("Annual financial trends", h2))
        trends = stock.financial_trends
        if trends.rows:
            story.append(
                simple_table(
                    ["Year", "Revenue", "Op. margin", "EBITDA margin", "Net income", "FCF", "Debt/equity", "ROE"],
                    [
                        [
                            row.period[:4],
                            _display_amount(row.revenue),
                            _display_percent(row.operating_margin),
                            _display_percent(row.ebitda_margin),
                            _display_amount(row.net_income),
                            _display_amount(row.free_cash_flow),
                            _display_scalar(row.debt_to_equity),
                            _display_percent(row.roe),
                        ]
                        for row in trends.rows
                    ],
                    [14 * mm, 29 * mm, 21 * mm, 23 * mm, 27 * mm, 25 * mm, 19 * mm, 18 * mm],
                    font_size=6.5,
                )
            )
            story.append(
                paragraph(
                    f"Currency: {trends.currency or 'not recorded'}; source: {trends.source or 'stored annual statements'}. {trends.note}",
                    definition,
                )
            )
        else:
            story.append(no_data("Annual trends unavailable", trends.note))

        capital = stock.capital_returns
        if capital is not None:
            story.append(Paragraph("Returns on capital and reinvestment", h2))
            if capital.status in {"insufficient", "not_applicable"}:
                story.append(
                    no_data(
                        "Capital-returns analysis unavailable",
                        " ".join(capital.notes) or "The required annual series were incomplete.",
                    )
                )
            else:
                story.append(
                    simple_table(
                        ["ROIC average", "ROIC stability", "Sector WACC range", "ROIC-WACC spread", "Reinvestment", "Sustainable growth"],
                        [[
                            _display_percent(capital.roic_average),
                            f"{capital.stability_label} ({capital.roic_years} years)",
                            f"{_display_percent(capital.wacc_low)} to {_display_percent(capital.wacc_high)}",
                            f"{_display_percent(capital.roic_wacc_spread_low)} to {_display_percent(capital.roic_wacc_spread_high)}",
                            _display_percent(capital.reinvestment_rate),
                            _display_percent(capital.implied_sustainable_growth),
                        ]],
                        [28 * mm, 32 * mm, 31 * mm, 33 * mm, 26 * mm, 26 * mm],
                        font_size=6.8,
                    )
                )
                story.append(
                    simple_table(
                        ["Year", "Tax", "NOPAT", "Average invested capital", "ROIC", "Reinvestment", "Status"],
                        [
                            [
                                row.period[:4],
                                f"{_display_percent(row.tax_rate)} - {row.tax_rate_source}",
                                _display_amount(row.nopat),
                                _display_amount(row.average_invested_capital),
                                _display_percent(row.roic),
                                _display_percent(row.reinvestment_rate),
                                row.status,
                            ]
                            for row in capital.rows[-5:]
                        ],
                        [14 * mm, 51 * mm, 25 * mm, 32 * mm, 18 * mm, 20 * mm, 16 * mm],
                        font_size=6.2,
                    )
                )
                allocation = capital.capital_allocation
                story.append(
                    simple_table(
                        ["5y capex", "Acquisitions", "Dividends", "Buybacks", "Issuance", "Debt reduction"],
                        [[
                            _display_amount(allocation.capex),
                            _display_amount(allocation.acquisitions),
                            _display_amount(allocation.dividends),
                            _display_amount(allocation.buybacks),
                            _display_amount(allocation.issuance),
                            _display_amount(allocation.debt_reduction),
                        ]],
                        [30 * mm, 29 * mm, 29 * mm, 29 * mm, 29 * mm, 30 * mm],
                        font_size=6.8,
                    )
                )
                for note in capital.notes:
                    story.append(paragraph(note, definition))
                for source in capital.provenance:
                    url = source.get("url", "")
                    label = f"{source.get('name', 'Source')} ({source.get('version', '')})"
                    if _is_http_url(url):
                        story.append(
                            rich(
                                f'- <link href="{_escape(url)}" color="{OKABE_ITO["blue"]}">{_escape(label)}</link>',
                                definition,
                            )
                        )

        valuation = stock.valuation
        if valuation is not None:
            story.append(Paragraph("Valuation and margin of safety", h2))
            if valuation.status != "available":
                story.append(
                    no_data(
                        "Valuation unavailable",
                        " ".join(valuation.notes) or "The required cash-flow evidence was unavailable.",
                    )
                )
            else:
                currency = str(_field(snapshot, "currency", "") or "")
                story.append(
                    callout(
                        CalloutView(
                            kind="context",
                            icon="i",
                            title=f"{valuation.verdict} - separate valuation view",
                            body=(
                                f"Current price {_display_amount(valuation.current_price, currency)}; "
                                f"fair-value range {_display_amount(valuation.fair_value_low, currency)} to "
                                f"{_display_amount(valuation.fair_value_high, currency)} as of {valuation.as_of_date}."
                            ),
                        )
                    )
                )
                story.append(
                    simple_table(
                        ["Reverse-DCF implied growth", "Historical FCF growth", "Sustainable growth", "Required uncertainty discount", "Margin of safety"],
                        [[
                            _display_percent(valuation.reverse_dcf_implied_growth),
                            _display_percent(valuation.historical_fcf_growth),
                            _display_percent(valuation.sustainable_growth),
                            _display_percent(valuation.required_uncertainty_discount),
                            _display_percent(valuation.margin_of_safety),
                        ]],
                        [37 * mm, 34 * mm, 34 * mm, 39 * mm, 32 * mm],
                        font_size=6.8,
                    )
                )
                story.append(
                    simple_table(
                        ["Scenario", "Growth", "Discount rate", "Terminal growth", "Cash-flow basis", "Fair value/share"],
                        [
                            [
                                scenario.name.title(),
                                _display_percent(scenario.growth_rate),
                                _display_percent(scenario.discount_rate),
                                _display_percent(scenario.terminal_growth_rate),
                                f"{scenario.cash_flow_multiplier:.2f}x",
                                _display_amount(scenario.fair_value_per_share, currency),
                            ]
                            for scenario in valuation.scenarios
                        ],
                        [25 * mm, 27 * mm, 30 * mm, 31 * mm, 31 * mm, 32 * mm],
                        font_size=6.8,
                    )
                )
                story.append(Paragraph("Valuation sensitivity", h3))
                story.append(
                    simple_table(
                        ["Discount rate", "Growth", "Fair value/share"],
                        [
                            [
                                _display_percent(point.discount_rate),
                                _display_percent(point.growth_rate),
                                _display_amount(point.fair_value_per_share, currency),
                            ]
                            for point in valuation.sensitivity
                        ],
                        [55 * mm, 55 * mm, 66 * mm],
                        font_size=6.8,
                    )
                )
                for note in valuation.notes:
                    story.append(paragraph(note, definition))

        story.append(Paragraph("3. What is recent news saying?", h2))
        story.append(paragraph(stock.recent_developments_note, definition))
        if stock.recent_developments:
            for item in stock.recent_developments[:3]:
                title = f"{item.category}: {item.headline}"
                if item.url:
                    story.append(
                        rich(
                            f'<link href="{_escape(item.url)}" color="{OKABE_ITO["blue"]}"><b>{_escape(title)}</b></link>',
                            small,
                        )
                    )
                else:
                    story.append(paragraph(title, small))
                story.append(
                    paragraph(
                        f"{item.summary} ({item.source}, {item.published or 'date unavailable'})",
                        small,
                    )
                )
        sentiment_chart = (
            image_flowable(_sentiment_gauge(stock.sentiment_score, stock.ticker), 110)
            if resolved_audience == "analyst"
            else None
        )
        if sentiment_chart is not None:
            story.append(sentiment_chart)
            story.append(paragraph(stock.sentiment_explanation, small))
        elif stock.sentiment_score is None:
            story.append(
                no_data(
                    "Not enough recent news evidence",
                    stock.sentiment_explanation,
                )
            )
        else:
            story.append(paragraph(stock.sentiment_explanation, small))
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

        story.append(Paragraph("Sources used in the narrative or score", h3))
        story.append(
            paragraph(
                f"Items screened: {stock.sources_screened}. Items used in scored sentiment modalities: "
                f"{stock.sources_used}.",
                small,
            )
        )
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

        story.append(Paragraph("5. How strong is the evidence, and what could change?", h2))
        confidence = (
            image_flowable(
                _confidence_chart(
                    stock.evidence_sufficiency,
                    stock.signal_agreement,
                    stock.ticker,
                ),
                110,
            )
            if resolved_audience == "analyst"
            else None
        )
        if confidence is not None:
            story.append(confidence)
        story.append(paragraph(stock.confidence_explanation, body))
        if not any(item.body == stock.boundary_text for item in stock.callouts[:2]):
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
                                _display_evidence_value(
                                    _field(point, "metric", ""),
                                    _field(point, "value", ""),
                                ),
                                _display_evidence_value(
                                    _field(point, "metric", ""),
                                    _field(point, "peer_median", ""),
                                ),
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
                            _display_scalar(_field(item, "weight", "")),
                            _display_scalar(_field(item, "score", "")),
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
                if _is_http_url(url):
                    seen_urls.add(url)
                    linked_title = rich(
                        f'<link href="{_escape(url)}" color="{OKABE_ITO["blue"]}">{_escape(title)}</link>',
                        small,
                    )
                    reference = url
                else:
                    linked_title = paragraph(title, small)
                    reference = f"Internal reference: {url}" if url else "Internal reference not recorded"
                source_rows.append([source, published, linked_title, reference])
            digest = (state.get("news_digest", {}) or {}).get(stock.ticker)
            for item in list(_field(digest, "items", []) or []):
                url = str(_field(item, "url", "") or "")
                if url and url in seen_urls:
                    continue
                if _is_http_url(url):
                    seen_urls.add(url)
                title = str(_field(item, "headline", "") or "Untitled")
                linked_title = (
                    rich(
                        f'<link href="{_escape(url)}" color="{OKABE_ITO["blue"]}">{_escape(title)}</link>',
                        small,
                    )
                    if _is_http_url(url)
                    else paragraph(title, small)
                )
                source_rows.append(
                    [
                        _field(item, "source", ""),
                        _field(item, "published_date", ""),
                        linked_title,
                        (
                            url
                            if _is_http_url(url)
                            else f"Internal reference: {url}"
                            if url
                            else "Internal reference not recorded"
                        ),
                    ]
                )
            source_rows = source_rows[:12]
            if source_rows:
                story.append(
                    simple_table(
                        ["Source", "Published", "Title", "Link or internal reference"],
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
                "The combined score is the bounded sum of printed contributions. Evidence strength describes "
                "evidence sufficiency and signal agreement; it is not a calibrated forecast probability. "
                f"{view.method_disclosure} This document is generated for research and information only and "
                "is not investment advice.",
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
            f"Page {document.page}",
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
