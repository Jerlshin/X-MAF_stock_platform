"""Evidence-first PDF report renderer for orchestrator state.

Design goals (project scope):
- Scores are presented together with the facts that produced them, so the
  reader can analyze and decide. Recommendation labels are demoted to a
  "model view" column, not a directive.
- Every sentiment-driven statement is backed by numbered citations with
  provenance URLs. Fundamental facts carry statement-period provenance.
- Charts: price performance (window follows the selected horizon), annual
  financial trends, balance-sheet structure, score composition, ownership
  breakdown, and cross-ticker score comparison.

Dependencies (reportlab, matplotlib) are imported lazily so the rest of the
pipeline keeps working without them; callers get a ``ReportDependencyError``
and can fall back to the Markdown report.
"""

from __future__ import annotations

import io
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

__all__ = ["ReportDependencyError", "render_pdf_report", "horizon_price_window_days"]


class ReportDependencyError(RuntimeError):
    """Raised when optional PDF/chart dependencies are unavailable."""


# --------------------------------------------------------------------------- helpers


def _object_field(payload: Any, field: str, default: Any = None) -> Any:
    if payload is None:
        return default
    if isinstance(payload, dict):
        return payload.get(field, default)
    return getattr(payload, field, default)


def _as_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if parsed != parsed:  # NaN
        return None
    return parsed


def _fmt_num(value: Any, digits: int = 2, suffix: str = "") -> str:
    parsed = _as_float(value)
    if parsed is None:
        return "—"
    return f"{parsed:.{digits}f}{suffix}"


def _fmt_money(value: Any, currency: str = "") -> str:
    parsed = _as_float(value)
    if parsed is None:
        return "—"
    magnitude = abs(parsed)
    if magnitude >= 1e12:
        text = f"{parsed / 1e12:.2f}T"
    elif magnitude >= 1e9:
        text = f"{parsed / 1e9:.2f}B"
    elif magnitude >= 1e6:
        text = f"{parsed / 1e6:.2f}M"
    elif magnitude >= 1e3:
        text = f"{parsed / 1e3:.1f}K"
    else:
        text = f"{parsed:.2f}"
    return f"{text} {currency}".strip()


def _fmt_pct(value: Any, digits: int = 1) -> str:
    parsed = _as_float(value)
    if parsed is None:
        return "—"
    return f"{parsed * 100.0:.{digits}f}%"


def _series_pairs(period_map: Any, limit: int = 5) -> List[Tuple[str, float]]:
    """Return [(fiscal-year label, value)] oldest -> newest from a period map."""
    if not isinstance(period_map, dict):
        return []
    pairs: List[Tuple[str, float]] = []
    for period, value in period_map.items():
        parsed = _as_float(value)
        if parsed is None:
            continue
        pairs.append((str(period)[:10], parsed))
    pairs.sort(key=lambda item: item[0])
    return pairs[-limit:]


def horizon_price_window_days(horizon: str) -> Tuple[int, str]:
    """Map the user-selected investment horizon to a price-chart lookback."""
    text = (horizon or "").lower()
    if "long" in text:
        return 5 * 365, "5 years"
    if "medium" in text or "mid" in text:
        return 2 * 365, "2 years"
    if "short" in text:
        return 183, "6 months"
    return 365, "1 year"


KEY_METRIC_LABELS: Dict[str, Tuple[str, str]] = {
    # metric key -> (display name, format: ratio|pct|score|plain)
    "roe": ("Return on equity", "pct"),
    "operating_margin": ("Operating margin", "pct"),
    "fcf_conversion": ("FCF conversion (FCF / net income)", "ratio"),
    "revenue_cagr_3y": ("Revenue CAGR (3y)", "pct"),
    "debt_to_equity": ("Debt to equity", "ratio"),
    "current_ratio": ("Current ratio", "ratio"),
    "price_to_fcf": ("Price to free cash flow", "ratio"),
    "pe_ratio": ("Price to earnings", "ratio"),
    "pb_ratio": ("Price to book", "ratio"),
    "total_asset_growth": ("Total asset growth", "pct"),
    "capex_intensity": ("Capex intensity", "pct"),
    "accruals": ("Accruals / avg assets", "pct"),
    "shares_outstanding_change": ("Share count change (YoY)", "pct"),
    "dividend_yield": ("Dividend yield", "pct"),
    "buyback_yield": ("Buyback yield", "pct"),
    "piotroski_f_score": ("Piotroski F-score", "plain"),
    "altman_z": ("Altman Z-score", "ratio"),
}


def _format_metric(name: str, value: Any) -> str:
    label, kind = KEY_METRIC_LABELS.get(name, (name, "ratio"))
    del label
    if kind == "pct":
        return _fmt_pct(value)
    if kind == "plain":
        parsed = _as_float(value)
        return "—" if parsed is None else f"{parsed:.0f}"
    return _fmt_num(value)


# --------------------------------------------------------------------------- charts


def _matplotlib():
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt  # noqa: F401

        return matplotlib.pyplot
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise ReportDependencyError(
            "matplotlib is required for report charts; install with "
            "`pip install matplotlib`."
        ) from exc


_PALETTE = ["#0072B2", "#009E73", "#E69F00", "#D55E00", "#CC79A7", "#56B4E9"]


def _fig_to_png(fig) -> io.BytesIO:
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=150, bbox_inches="tight")
    plt_module = _matplotlib()
    plt_module.close(fig)
    buffer.seek(0)
    return buffer


def _chart_score_overview(recommendations: List[Any], outputs_by_ticker: Dict[str, Any]) -> Optional[io.BytesIO]:
    if not recommendations:
        return None
    plt = _matplotlib()
    tickers, combined, fundamental = [], [], []
    ordered = sorted(
        recommendations,
        key=lambda rec: _as_float(_object_field(rec, "combined_score", 0.0)) or 0.0,
    )
    for rec in ordered:
        ticker = str(_object_field(rec, "ticker", ""))
        tickers.append(ticker)
        combined.append(_as_float(_object_field(rec, "combined_score", 0.0)) or 0.0)
        output = outputs_by_ticker.get(ticker)
        fundamental.append(_as_float(_object_field(output, "alpha_score", 0.0)) or 0.0)
    fig, ax = plt.subplots(figsize=(7.0, 0.5 + 0.55 * len(tickers)))
    positions = range(len(tickers))
    ax.barh([p + 0.2 for p in positions], combined, height=0.38, color=_PALETTE[0], label="Combined score")
    ax.barh([p - 0.2 for p in positions], fundamental, height=0.38, color=_PALETTE[1], label="Fundamental score")
    ax.set_yticks(list(positions))
    ax.set_yticklabels(tickers, fontsize=9)
    ax.set_xlim(0, 100)
    ax.set_xlabel("Score (0-100)", fontsize=9)
    ax.legend(fontsize=8, loc="lower right")
    ax.grid(axis="x", alpha=0.25)
    ax.set_title("Cross-ticker score comparison", fontsize=11)
    return _fig_to_png(fig)


def _chart_price_history(frame: Any, ticker: str, window_label: str) -> Optional[io.BytesIO]:
    if frame is None or getattr(frame, "empty", True):
        return None
    close_column = None
    for candidate in ("close", "Close", "adj_close", "Adj Close"):
        if candidate in getattr(frame, "columns", []):
            close_column = candidate
            break
    if close_column is None:
        return None
    series = frame[close_column].dropna()
    if len(series) < 2:
        return None
    plt = _matplotlib()
    fig, ax = plt.subplots(figsize=(7.0, 2.6))
    ax.plot(series.index, series.values, color=_PALETTE[0], linewidth=1.4)
    first, last = float(series.iloc[0]), float(series.iloc[-1])
    change = (last / first - 1.0) * 100.0 if first else 0.0
    ax.set_title(
        f"{ticker} closing price — {window_label} (return {change:+.1f}%)",
        fontsize=11,
    )
    ax.grid(alpha=0.25)
    ax.tick_params(labelsize=8)
    fig.autofmt_xdate()
    return _fig_to_png(fig)


def _chart_financial_trends(derived: Dict[str, Any], ticker: str, currency: str) -> Optional[io.BytesIO]:
    revenue = _series_pairs(derived.get("annual_revenue"))
    net_income = _series_pairs(derived.get("annual_net_income"))
    fcf = _series_pairs(derived.get("annual_free_cash_flow"))
    if not revenue and not net_income and not fcf:
        return None
    plt = _matplotlib()
    periods = [label[:4] for label, _ in revenue] or [label[:4] for label, _ in net_income]
    fig, ax = plt.subplots(figsize=(7.0, 2.6))
    groups = [("Revenue", revenue), ("Net income", net_income), ("Free cash flow", fcf)]
    width = 0.27
    for offset, (label, pairs) in enumerate(groups):
        if not pairs:
            continue
        values_by_period = dict(pairs)
        xs, ys = [], []
        for index, period in enumerate(periods):
            match = next((v for k, v in values_by_period.items() if k[:4] == period), None)
            if match is None:
                continue
            xs.append(index + (offset - 1) * width)
            ys.append(match / 1e9)
        ax.bar(xs, ys, width=width, color=_PALETTE[offset], label=label)
    ax.set_xticks(range(len(periods)))
    ax.set_xticklabels(periods, fontsize=8)
    ax.set_ylabel(f"{currency} billions" if currency else "billions", fontsize=8)
    ax.legend(fontsize=8)
    ax.grid(axis="y", alpha=0.25)
    ax.set_title(f"{ticker} annual financial trends", fontsize=11)
    return _fig_to_png(fig)


def _chart_balance_sheet(derived: Dict[str, Any], ticker: str, currency: str) -> Optional[io.BytesIO]:
    assets = _series_pairs(derived.get("annual_total_assets"))
    liabilities = _series_pairs(derived.get("annual_total_liabilities"))
    equity = _series_pairs(derived.get("annual_equity"))
    debt = _series_pairs(derived.get("annual_total_debt"))
    cash = _series_pairs(derived.get("annual_cash"))
    if not assets and not equity and not debt:
        return None
    plt = _matplotlib()
    periods = [label[:4] for label, _ in (assets or equity or debt)]
    fig, ax = plt.subplots(figsize=(7.0, 2.6))
    groups = [
        ("Total assets", assets),
        ("Total liabilities", liabilities),
        ("Equity", equity),
        ("Total debt", debt),
        ("Cash", cash),
    ]
    present = [(label, pairs) for label, pairs in groups if pairs]
    width = min(0.8 / max(len(present), 1), 0.2)
    for offset, (label, pairs) in enumerate(present):
        values_by_period = dict(pairs)
        xs, ys = [], []
        for index, period in enumerate(periods):
            match = next((v for k, v in values_by_period.items() if k[:4] == period), None)
            if match is None:
                continue
            xs.append(index + (offset - (len(present) - 1) / 2.0) * width)
            ys.append(match / 1e9)
        ax.bar(xs, ys, width=width, color=_PALETTE[offset % len(_PALETTE)], label=label)
    ax.set_xticks(range(len(periods)))
    ax.set_xticklabels(periods, fontsize=8)
    ax.set_ylabel(f"{currency} billions" if currency else "billions", fontsize=8)
    ax.legend(fontsize=7, ncol=2)
    ax.grid(axis="y", alpha=0.25)
    ax.set_title(f"{ticker} balance-sheet structure", fontsize=11)
    return _fig_to_png(fig)


def _chart_score_composition(output: Any, ticker: str) -> Optional[io.BytesIO]:
    contributions = list(_object_field(output, "top_drivers", []) or [])
    pillars = [
        ("Quality", _as_float(_object_field(output, "raw_quality_score"))),
        ("Growth", _as_float(_object_field(output, "raw_growth_score"))),
        ("Safety", _as_float(_object_field(output, "raw_safety_score"))),
        ("Valuation", _as_float(_object_field(output, "raw_valuation_score"))),
    ]
    pillars = [(name, value) for name, value in pillars if value is not None]
    if not pillars and not contributions:
        return None
    plt = _matplotlib()
    fig, axes = plt.subplots(1, 2, figsize=(7.0, 2.4))
    if pillars:
        names = [name for name, _ in pillars]
        values = [value for _, value in pillars]
        axes[0].bar(names, values, color=_PALETTE[: len(names)])
        axes[0].set_ylim(0, 10)
        axes[0].set_title("Factor pillar scores (0-10 vs peers)", fontsize=9)
        axes[0].tick_params(labelsize=8)
        axes[0].grid(axis="y", alpha=0.25)
    else:
        axes[0].axis("off")
    if contributions:
        names = [str(name) for name, _ in contributions]
        values = [_as_float(value) or 0.0 for _, value in contributions]
        axes[1].barh(names, values, color=_PALETTE[1])
        axes[1].set_title("Top score contributions (points)", fontsize=9)
        axes[1].tick_params(labelsize=8)
        axes[1].grid(axis="x", alpha=0.25)
        axes[1].invert_yaxis()
    else:
        axes[1].axis("off")
    fig.suptitle(f"{ticker} score composition", fontsize=11)
    fig.tight_layout(rect=(0, 0, 1, 0.92))
    return _fig_to_png(fig)


def _chart_ownership(overlay: Any, ticker: str) -> Optional[io.BytesIO]:
    slices = [
        ("Promoter", _as_float(_object_field(overlay, "promoter_pct"))),
        ("FII", _as_float(_object_field(overlay, "fii_pct"))),
        ("DII", _as_float(_object_field(overlay, "dii_pct"))),
        ("Public / other", _as_float(_object_field(overlay, "public_pct"))),
    ]
    slices = [(name, value) for name, value in slices if value is not None and value > 0]
    if len(slices) < 2:
        return None
    plt = _matplotlib()
    total = sum(value for _, value in slices)
    if total < 100.0 - 1e-6:
        slices.append(("Unclassified", 100.0 - total))
    fig, ax = plt.subplots(figsize=(3.4, 2.6))
    ax.pie(
        [value for _, value in slices],
        labels=[name for name, _ in slices],
        autopct="%1.1f%%",
        colors=_PALETTE[: len(slices)],
        textprops={"fontsize": 7},
    )
    ax.set_title(f"{ticker} shareholding pattern", fontsize=10)
    return _fig_to_png(fig)


def _chart_sentiment(output: Any, ticker: str) -> Optional[io.BytesIO]:
    modalities = _object_field(output, "modalities", {}) or {}
    rows = []
    for name in ("news", "social", "transcript"):
        metric = _object_field(modalities, name) or _object_field(output, f"{name}_sentiment")
        score = _as_float(_object_field(metric, "score"))
        samples = _as_float(_object_field(metric, "sample_size"))
        if score is not None and (samples is None or samples > 0):
            rows.append((name.title(), score, int(samples or 0)))
    if not rows:
        return None
    plt = _matplotlib()
    fig, ax = plt.subplots(figsize=(3.4, 2.2))
    names = [f"{name}\n(n={count})" for name, _, count in rows]
    values = [value for _, value, _ in rows]
    colors = [_PALETTE[1] if value >= 0 else _PALETTE[3] for value in values]
    ax.bar(names, values, color=colors)
    ax.set_ylim(-1, 1)
    ax.axhline(0, color="#334155", linewidth=0.8)
    ax.grid(axis="y", alpha=0.25)
    ax.tick_params(labelsize=8)
    ax.set_title(f"{ticker} sentiment by channel", fontsize=10)
    return _fig_to_png(fig)


# --------------------------------------------------------------------------- price data


def _fetch_price_frames(
    state: Dict[str, Any],
    price_fetcher: Optional[Callable[[str, str, str], Any]],
) -> Tuple[Dict[str, Any], str, List[str]]:
    """Fetch per-ticker close-price history sized to the selected horizon."""
    notes: List[str] = []
    window_days, window_label = horizon_price_window_days(str(state.get("horizon", "")))
    as_of_text = str(state.get("as_of_date", "")).strip()
    if not as_of_text:
        return {}, window_label, ["price history skipped: report as-of date is missing"]
    try:
        end = datetime.strptime(as_of_text[:10], "%Y-%m-%d").date()
    except ValueError:
        return {}, window_label, [f"price history skipped: invalid as-of date {as_of_text!r}"]
    start = end - timedelta(days=window_days)

    frames: Dict[str, Any] = {
        str(ticker): frame
        for ticker, frame in dict(state.get("price_frames", {}) or {}).items()
        if frame is not None
    }

    # Rendering never constructs a provider. This module used to fall back to
    # building its own MarketDataService when no fetcher was injected, which
    # meant a *renderer* could open a network connection mid-report — and did
    # so on the replay path, where any live read invalidates the reproduction.
    # A missing fetcher is now a recorded gap, not a silent retrieval.
    fetch = price_fetcher
    missing = [str(t) for t in state.get("tickers", []) if str(t) not in frames]
    if fetch is None:
        if missing:
            notes.append(
                "price history unavailable: no price_fetcher supplied and the "
                f"state carries no frame for {', '.join(sorted(missing))}"
            )
        return frames, window_label, notes

    for ticker in state.get("tickers", []):
        if str(ticker) in frames:
            continue
        try:
            frames[ticker] = fetch(str(ticker), start.isoformat(), end.isoformat())
        except Exception as exc:
            notes.append(f"{ticker}: price history unavailable ({type(exc).__name__})")
    return frames, window_label, notes


# --------------------------------------------------------------------------- pdf


def render_pdf_report(
    state: Dict[str, Any],
    path: str | Path,
    *,
    price_fetcher: Optional[Callable[[str, str, str], Any]] = None,
    audience: str = "retail",
) -> Path:
    """Render the layered retail report and optional analyst appendix."""

    from investment_research.reporting.render.pdf_layout import (
        render_layered_pdf_report,
    )

    return render_layered_pdf_report(
        state,
        path,
        price_fetcher=price_fetcher,
        audience=audience,
    )


def _render_legacy_pdf_report(
    state: Dict[str, Any],
    path: str | Path,
    *,
    price_fetcher: Optional[Callable[[str, str, str], Any]] = None,
) -> Path:
    """Render the evidence-first PDF report and return the written path."""
    try:
        from reportlab.lib import colors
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
        raise ReportDependencyError(
            "reportlab is required for PDF reports; install with `pip install reportlab`."
        ) from exc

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
        pdfmetrics.registerFont(TTFont("StockStartUnicode", regular_path))
        pdfmetrics.registerFont(TTFont("StockStartUnicode-Bold", bold_path))
        body_font = "StockStartUnicode"
        bold_font = "StockStartUnicode-Bold"
    except Exception:
        # Report remains usable without the optional Unicode font, though the
        # dependency test will flag missing rupee-glyph coverage.
        pass

    output_path = Path(path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "body",
        parent=styles["BodyText"],
        fontName=body_font,
        fontSize=8.5,
        leading=11.5,
    )
    small = ParagraphStyle("small", parent=body, fontSize=7.5, leading=9.5, textColor=colors.HexColor("#475569"))
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontName=bold_font, fontSize=17, spaceAfter=6)
    h2 = ParagraphStyle(
        "h2",
        parent=styles["Heading2"],
        fontName=bold_font,
        fontSize=12.5,
        spaceBefore=10,
        spaceAfter=4,
        keepWithNext=True,
    )
    h3 = ParagraphStyle(
        "h3",
        parent=styles["Heading3"],
        fontName=bold_font,
        fontSize=10.5,
        spaceBefore=8,
        spaceAfter=3,
        keepWithNext=True,
    )

    grid_style = TableStyle(
        [
            ("FONTSIZE", (0, 0), (-1, -1), 7.5),
            ("FONTNAME", (0, 0), (-1, -1), body_font),
            ("FONTNAME", (0, 0), (-1, 0), bold_font),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#94a3b8")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ]
    )

    def cell(text: str, style: ParagraphStyle = body) -> Paragraph:
        return Paragraph(str(text), style)

    def make_table(header: List[str], rows: List[List[Any]], widths: Optional[List[float]] = None) -> Table:
        data = [[cell(f"<b>{item}</b>") for item in header]]
        for row in rows:
            data.append([item if isinstance(item, Paragraph) else cell(item) for item in row])
        table = Table(data, colWidths=widths, repeatRows=1)
        table.setStyle(grid_style)
        return table

    def image_flowable(buffer: Optional[io.BytesIO], width_mm: float) -> Optional[Image]:
        if buffer is None:
            return None
        from reportlab.lib.utils import ImageReader

        reader = ImageReader(buffer)
        raw_width, raw_height = reader.getSize()
        buffer.seek(0)
        width = width_mm * mm
        height = width * raw_height / raw_width
        return Image(buffer, width=width, height=height)

    # ------------------------------------------------------------------ data
    outputs = list(state.get("fundamental_outputs", []))
    outputs_by_ticker = {str(_object_field(o, "ticker", "")): o for o in outputs}
    snapshots_by_ticker = {
        str(_object_field(s, "ticker", "")): s for s in state.get("fundamental_snapshots", [])
    }
    recommendations = list(state.get("combined_recommendations", []))
    recs_by_ticker = {str(_object_field(r, "ticker", "")): r for r in recommendations}
    sentiment_outputs = state.get("sentiment_outputs", {}) or {}
    text_corpus = state.get("text_corpus_stream", {}) or {}
    ownership_overlays = state.get("ownership_overlays", {}) or {}
    regime_output = state.get("regime_output")
    diagnostics = list(state.get("diagnostics", []))
    errors = state.get("errors", {}) or {}
    evidence_context = state.get("recommendation_evidence_context", {}) or {}
    news_digest = state.get("news_digest", {}) or {}
    horizon = str(state.get("horizon", ""))
    has_model_signal = any(
        _object_field(output, "model_ensemble_rank") is not None
        for output in outputs
    )
    view_label = "Model view" if has_model_signal else "Rule-based view"

    price_frames, window_label, price_notes = _fetch_price_frames(state, price_fetcher)

    tickers = [str(t) for t in state.get("tickers", [])] or sorted(outputs_by_ticker)
    ordered_tickers = sorted(
        tickers,
        key=lambda t: -(_as_float(_object_field(recs_by_ticker.get(t), "combined_score")) or -1e9),
    )

    story: List[Any] = []

    # ------------------------------------------------------------------ cover / how to read
    story.append(Paragraph("Stock Research Report", h1))
    story.append(
        Paragraph(
            "Evidence-first multi-agent analysis — scores, underlying facts, and sources "
            "for your own decision.",
            small,
        )
    )
    story.append(Spacer(1, 4 * mm))
    story.append(
        make_table(
            ["Run ID", "As of", "Horizon", "Market", "Tickers"],
            [[
                str(state.get("run_id", "")),
                str(state.get("as_of_date", "")),
                horizon or "—",
                str(state.get("market", "")) or "—",
                ", ".join(tickers),
            ]],
        )
    )
    story.append(Spacer(1, 3 * mm))
    story.append(Paragraph("How to read this report", h2))
    story.append(
        Paragraph(
            "This report does not tell you what to do. It shows how each score was produced and "
            "the facts behind it: factor evidence versus sector peers, financial statement trends, "
            "price behaviour over your selected horizon, news sentiment with linked sources, and "
            f"the market regime backdrop. The <b>{view_label.lower()}</b> column is the system's own reading "
            "of the combined score — treat it as one input among the facts, not as advice. "
            "Confidence flags tell you how complete the underlying data was.",
            body,
        )
    )
    story.append(Spacer(1, 2 * mm))
    story.append(
        Paragraph(
            "Scores: fundamental 0-100 (peer-relative factor composite), sentiment -1 to +1 "
            "(evidence-weighted), combined 0-100 (fundamental adjusted by sentiment and regime, "
            f"weighted for a {horizon or 'default'} horizon).",
            small,
        )
    )

    # ------------------------------------------------------------------ overview
    story.append(Paragraph("Run Overview", h2))
    if recommendations:
        rows = []
        for ticker in ordered_tickers:
            rec = recs_by_ticker.get(ticker)
            output = outputs_by_ticker.get(ticker)
            sentiment = sentiment_outputs.get(ticker)
            rows.append(
                [
                    ticker,
                    _fmt_num(_object_field(rec, "combined_score"), 1),
                    _fmt_num(_object_field(output, "alpha_score"), 1),
                    _fmt_num(_object_field(sentiment, "composite_score"), 2)
                    if sentiment is not None
                    else "—",
                    str(
                        _object_field(
                            _object_field(rec, "confidence_assessment"),
                            "label",
                            _object_field(rec, "adjusted_confidence", "—"),
                        )
                    ),
                    str(_object_field(rec, "published_label", _object_field(rec, "final_label", "—"))),
                ]
            )
        story.append(
            make_table(
                ["Ticker", "Combined", "Fundamental", "Sentiment", "Confidence", view_label],
                rows,
                widths=[28 * mm, 22 * mm, 24 * mm, 22 * mm, 24 * mm, 40 * mm],
            )
        )
        overview_chart = image_flowable(
            _chart_score_overview(recommendations, outputs_by_ticker), 150
        )
        if overview_chart is not None:
            story.append(Spacer(1, 3 * mm))
            story.append(overview_chart)

    # regime panel
    story.append(Paragraph("Market Regime Backdrop", h2))
    if regime_output is not None:
        story.append(
            make_table(
                ["Overall", "Equity trend", "Volatility", "Rates", "Macro growth", "Sub-regime coverage"],
                [[
                    str(_object_field(regime_output, "overall_regime", "UNKNOWN")),
                    str(_object_field(regime_output, "equity_trend_regime", "UNKNOWN")),
                    str(_object_field(regime_output, "volatility_regime", "UNKNOWN")),
                    str(_object_field(regime_output, "rate_regime", "UNKNOWN")),
                    str(_object_field(regime_output, "macro_growth_regime", "UNKNOWN")),
                    _fmt_num(
                        _object_field(
                            regime_output,
                            "subregime_coverage",
                            _object_field(regime_output, "confidence"),
                        ),
                        2,
                    ),
                ]],
            )
        )
        drivers = list(_object_field(regime_output, "drivers", []) or [])
        for driver in drivers:
            story.append(Paragraph(f"• {driver}", small))
    else:
        story.append(Paragraph("Regime output was not generated for this run.", small))

    model_status = evidence_context.get("model_status")
    if model_status:
        story.append(
            Paragraph(
                f"Model readiness: {model_status} "
                f"({'model-assisted' if has_model_signal else 'deterministic-only'}).",
                small,
            )
        )
    for note in price_notes:
        story.append(Paragraph(f"Note: {note}", small))

    # ------------------------------------------------------------------ per ticker
    for ticker in ordered_tickers:
        output = outputs_by_ticker.get(ticker)
        snapshot = snapshots_by_ticker.get(ticker)
        rec = recs_by_ticker.get(ticker)
        sentiment = sentiment_outputs.get(ticker)
        overlay = ownership_overlays.get(ticker)
        derived = dict(_object_field(snapshot, "derived_metrics", {}) or {})
        currency = str(_object_field(output, "currency", "") or _object_field(snapshot, "currency", ""))
        references: List[Tuple[str, str, str, str]] = []  # (source, title, date, url)

        story.append(PageBreak())
        sector = str(_object_field(snapshot, "sector", "") or "—")
        industry = str(_object_field(snapshot, "industry", "") or "—")
        story.append(Paragraph(f"{ticker}", h1))
        story.append(
            Paragraph(
                f"Sector: {sector} &nbsp;|&nbsp; Industry: {industry} &nbsp;|&nbsp; "
                f"Peer universe: {_object_field(output, 'peer_group_type', 'unknown')}:"
                f"{_object_field(output, 'peer_group_label', 'unknown')} "
                f"(n={_object_field(output, 'peer_count', 0)})",
                small,
            )
        )
        story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor("#94a3b8")))
        story.append(Spacer(1, 2 * mm))

        # score summary
        statement_age = _object_field(output, "annual_statement_age_days")
        summary_rows = [[
            _fmt_num(_object_field(rec, "combined_score"), 1),
            _fmt_num(_object_field(output, "alpha_score"), 1),
            _fmt_num(_object_field(sentiment, "composite_score"), 2) if sentiment is not None else "—",
            str(
                _object_field(
                    _object_field(rec, "confidence_assessment"),
                    "label",
                    _object_field(rec, "adjusted_confidence", "—"),
                )
            ),
            str(_object_field(rec, "raw_label", _object_field(rec, "final_label", "—"))),
            str(_object_field(rec, "published_label", _object_field(rec, "final_label", "—"))),
        ]]
        story.append(
            make_table(
                ["Combined", "Fundamental", "Sentiment", "Confidence", "Raw view", "Published view"],
                summary_rows,
            )
        )
        source_version = _object_field(snapshot, "source_version", "yfinance")
        statement_basis = str(_object_field(output, "statement_basis", "audited_annual"))
        effective_age = _object_field(output, "effective_statement_age_days")
        if statement_basis == "unaudited_interim_ttm":
            effective_period = _object_field(output, "effective_period_end", "—")
            provenance = (
                f"Fundamental facts below come from {source_version} quarterly statements, "
                f"combined into a trailing-twelve-month view to the quarter ending {effective_period}"
            )
            if effective_age is not None:
                provenance += f" ({effective_age} days old at report date)"
            annual_period = _object_field(output, "fiscal_period_end", "—")
            provenance += (
                f". This company's latest annual filing (period end {annual_period}"
                + (f", {statement_age} days old" if statement_age is not None else "")
                + ") was too old to describe the business today, so the more recent "
                "quarterly results are used instead. Quarterly figures are unaudited, "
                "and year-on-year growth measures below still come from the annual statements"
            )
        else:
            provenance = (
                f"Fundamental facts below come from {source_version} "
                f"annual statements, fiscal period end {_object_field(output, 'fiscal_period_end', '—')}"
            )
            if statement_age is not None:
                provenance += f" ({statement_age} days old at report date)"
        story.append(Paragraph(provenance + ".", small))

        # why this score — factor evidence
        story.append(Paragraph("Why this score — factor evidence vs peers", h2))
        evidence = list(_object_field(output, "evidence", []) or [])
        if evidence:
            rows = []
            for point in evidence:
                impact = str(_object_field(point, "impact", ""))
                impact_text = "▲ supports score" if impact == "positive" else "▼ drags score"
                rows.append(
                    [
                        str(_object_field(point, "metric", "")),
                        _fmt_num(_object_field(point, "value")),
                        _fmt_num(_object_field(point, "peer_median")),
                        impact_text,
                        str(_object_field(point, "note", "")),
                    ]
                )
            story.append(
                make_table(
                    ["Metric", "Company", "Peer median", "Impact", "Note"],
                    rows,
                    widths=[45 * mm, 22 * mm, 24 * mm, 28 * mm, 41 * mm],
                )
            )
        else:
            story.append(
                Paragraph(
                    "No peer-comparable factor evidence was captured for this run; the score "
                    "relied on the composite factors and model signal only.",
                    small,
                )
            )

        composition_chart = image_flowable(_chart_score_composition(output, ticker), 150)
        if composition_chart is not None:
            story.append(Spacer(1, 2 * mm))
            story.append(composition_chart)

        red_flags = list(_object_field(output, "red_flags", []) or [])
        if red_flags:
            story.append(Paragraph("Red flags identified", h3))
            for flag in red_flags:
                story.append(Paragraph(f"• {flag}", body))

        # key metrics
        key_metrics = dict(_object_field(output, "key_metrics", {}) or {})
        metric_items = [
            (KEY_METRIC_LABELS.get(name, (name, ""))[0], _format_metric(name, value))
            for name, value in key_metrics.items()
            if value is not None
        ]
        if metric_items:
            story.append(Paragraph("Key metrics", h3))
            half = (len(metric_items) + 1) // 2
            left, right = metric_items[:half], metric_items[half:]
            rows = []
            for index in range(half):
                row = [left[index][0], left[index][1]]
                row.extend(list(right[index]) if index < len(right) else ["", ""])
                rows.append(row)
            story.append(
                make_table(
                    ["Metric", "Value", "Metric", "Value"],
                    rows,
                    widths=[52 * mm, 26 * mm, 52 * mm, 26 * mm],
                )
            )

        # price + financial charts
        price_chart = image_flowable(
            _chart_price_history(price_frames.get(ticker), ticker, window_label), 150
        )
        if price_chart is not None:
            story.append(Paragraph(f"Price performance ({window_label}, horizon-matched)", h2))
            story.append(price_chart)

        trends_chart = image_flowable(_chart_financial_trends(derived, ticker, currency), 150)
        balance_chart = image_flowable(_chart_balance_sheet(derived, ticker, currency), 150)
        if trends_chart is not None or balance_chart is not None:
            if trends_chart is not None:
                story.append(
                    KeepTogether(
                        [
                            Paragraph("Financial statements", h2),
                            trends_chart,
                        ]
                    )
                )
            elif balance_chart is not None:
                story.append(
                    KeepTogether(
                        [
                            Paragraph("Financial statements", h2),
                            balance_chart,
                        ]
                    )
                )
                balance_chart = None
            if balance_chart is not None:
                story.append(Spacer(1, 2 * mm))
                story.append(balance_chart)

        # ownership
        ownership_chart = image_flowable(_chart_ownership(overlay, ticker), 90)
        if ownership_chart is not None or overlay is not None:
            story.append(Paragraph("Ownership and flows", h2))
            if ownership_chart is not None:
                story.append(ownership_chart)
            if overlay is not None:
                detail_rows = [[
                    str(_object_field(overlay, "latest_filing_date", None) or "—"),
                    _fmt_num(_object_field(overlay, "promoter_pct"), 2, "%"),
                    _fmt_num(_object_field(overlay, "promoter_pledge_pct"), 2, "%"),
                    _fmt_num(_object_field(overlay, "promoter_holding_change_qoq"), 2, " pp"),
                    _fmt_money(_object_field(overlay, "net_bulk_deal_flow_30d"), currency),
                    _fmt_money(_object_field(overlay, "insider_net_buy_90d"), currency),
                ]]
                story.append(
                    make_table(
                        [
                            "Filed through",
                            "Promoter %",
                            "Pledged %",
                            "QoQ change",
                            "30d bulk/block flow",
                            "90d insider flow",
                        ],
                        detail_rows,
                    )
                )
        else:
            story.append(Paragraph("Ownership and flows", h2))
            story.append(
                Paragraph(
                    "No filed point-in-time ownership evidence was available by the report date; "
                    "ownership made no score adjustment.",
                    small,
                )
            )

        # sentiment evidence with citations
        sentiment_chart = (
            image_flowable(_chart_sentiment(sentiment, ticker), 90)
            if sentiment is not None
            else None
        )
        if sentiment_chart is not None:
            story.append(
                KeepTogether(
                    [
                        Paragraph("Sentiment evidence and sources", h2),
                        sentiment_chart,
                    ]
                )
            )
        else:
            story.append(Paragraph("Sentiment evidence and sources", h2))
        if sentiment is not None:
            narrative = _object_field(sentiment, "narrative")
            driver_claims: List[str] = []
            if narrative is not None:
                for driver in _object_field(narrative, "drivers", []) or []:
                    claim = str(_object_field(driver, "claim", "")).strip()
                    if claim:
                        driver_claims.append(claim)
            if not driver_claims:
                driver_claims = [
                    str(item)
                    for item in (_object_field(sentiment, "interpretability_drivers", []) or [])
                ]
            if driver_claims:
                story.append(Paragraph("What drove the sentiment score", h3))
                for claim in driver_claims:
                    story.append(Paragraph(f"• {claim}", body))

            payloads = list(text_corpus.get(ticker, []) or [])
            if payloads:
                story.append(Paragraph("Source material analyzed", h3))
                rows = []
                for payload in payloads:
                    source = str(
                        _object_field(payload, "source_name", None)
                        or _object_field(payload, "source", "unknown")
                    )
                    title = str(
                        _object_field(payload, "title", None)
                        or _object_field(payload, "headline", "Untitled")
                    )
                    url = str(_object_field(payload, "canonical_url", "") or "")
                    published = str(_object_field(payload, "published_at", "") or "")[:10]
                    references.append((source, title, published, url))
                    marker = len(references)
                    rows.append([f"[{marker}]", source, published, title])
                story.append(
                    make_table(
                        ["Ref", "Source", "Published", "Headline"],
                        rows,
                        widths=[10 * mm, 22 * mm, 24 * mm, 104 * mm],
                    )
                )
            else:
                story.append(
                    Paragraph("No source text payloads were captured for this ticker.", small)
                )
        else:
            story.append(
                Paragraph(
                    "No sentiment output was generated; the combined score used fundamentals "
                    "and regime context only.",
                    small,
                )
            )

        # recent company developments (news digest — context, not scored)
        digest = news_digest.get(ticker)
        story.append(Paragraph("Recent Company Developments", h2))
        if digest is not None and _object_field(digest, "has_items"):
            article_count = _object_field(digest, "article_count", 0)
            source_count = _object_field(digest, "source_count", 0)
            date_range = _object_field(digest, "date_range", "") or "recent window"
            window_days = _object_field(digest, "window_days", 0)
            story.append(
                Paragraph(
                    f"Context only — not used in scoring. {article_count} tracked article(s) "
                    f"from {source_count} source(s) over the last {window_days} days "
                    f"({date_range}). Each item links to its source below.",
                    small,
                )
            )
            current_category = None
            for item in _object_field(digest, "items", []) or []:
                category_label = _object_field(item, "category_label", "")
                if category_label != current_category:
                    current_category = category_label
                    story.append(Paragraph(category_label, h3))
                marker = len(references) + 1
                references.append(
                    (
                        str(_object_field(item, "source", "")),
                        str(_object_field(item, "headline", "")),
                        str(_object_field(item, "published_date", "")),
                        str(_object_field(item, "url", "")),
                    )
                )
                tag = "summary" if _object_field(item, "is_summary") else "excerpt"
                headline = str(_object_field(item, "headline", ""))
                excerpt = str(_object_field(item, "excerpt", ""))
                source = str(_object_field(item, "source", ""))
                published = str(_object_field(item, "published_date", ""))
                story.append(
                    Paragraph(
                        f"<b>{headline}</b> "
                        f'<font color="#64748b">({source}, {published}) [{marker}]</font>',
                        body,
                    )
                )
                story.append(Paragraph(f"<i>{tag}:</i> {excerpt}", small))
        elif digest is not None and _object_field(digest, "status") == "unavailable":
            story.append(
                Paragraph(
                    "The news store was not available for this run, so recent developments "
                    "could not be compiled.",
                    small,
                )
            )
        else:
            story.append(
                Paragraph(
                    "No recent tracked news was found for this ticker in the digest window. "
                    "Enable EXA ingestion or widen the lookback to populate this section.",
                    small,
                )
            )

        # combiner reasoning
        if rec is not None:
            story.append(Paragraph("How the combined score was assembled", h2))
            contributions = list(_object_field(rec, "score_contributions", []) or [])
            if contributions:
                story.append(
                    make_table(
                        ["Component", "Points", "Reason"],
                        [
                            [
                                str(_object_field(item, "key", "")),
                                _fmt_num(_object_field(item, "points"), 2),
                                str(_object_field(item, "reason", "")),
                            ]
                            for item in contributions
                        ],
                        widths=[45 * mm, 18 * mm, 97 * mm],
                    )
                )
                reconciled = sum(
                    _as_float(_object_field(item, "points")) or 0.0
                    for item in contributions
                )
                story.append(
                    Paragraph(
                        f"Waterfall reconciliation: {reconciled:.2f} points; "
                        f"published combined score {_fmt_num(_object_field(rec, 'combined_score'), 2)}.",
                        small,
                    )
                )
            for modifier in _object_field(rec, "modifiers", []) or []:
                story.append(Paragraph(f"• {modifier}", body))
            warnings = list(_object_field(rec, "risk_warnings", []) or [])
            if warnings:
                story.append(Paragraph("Risk warnings", h3))
                for warning in warnings:
                    story.append(Paragraph(f"• {warning}", body))
            assessment = _object_field(rec, "confidence_assessment")
            if assessment is not None:
                story.append(Paragraph("Analysis confidence", h3))
                story.append(
                    Paragraph(
                        f"<b>{_object_field(assessment, 'label', '—')}</b>: "
                        f"evidence sufficiency E={_fmt_num(_object_field(assessment, 'evidence_sufficiency'), 2)}, "
                        f"signal agreement A={_fmt_num(_object_field(assessment, 'signal_agreement'), 2)}, "
                        f"computed over n={_object_field(assessment, 'n_signals', 0)} directional signals. "
                        "This describes evidence and agreement, not historical predictive reliability.",
                        body,
                    )
                )
                assessment_components = list(_object_field(assessment, "components", []) or [])
                if assessment_components:
                    story.append(
                        make_table(
                            ["Evidence component", "Weight", "Score", "Contribution", "Status"],
                            [
                                [
                                    str(_object_field(item, "label", "")),
                                    _fmt_num(_object_field(item, "weight"), 2),
                                    _fmt_num(_object_field(item, "score"), 2),
                                    _fmt_num(_object_field(item, "contribution"), 3),
                                    str(_object_field(item, "status", "")),
                                ]
                                for item in assessment_components
                            ],
                        )
                    )
            distances = _object_field(rec, "boundary_distances", {}) or {}
            if distances:
                story.append(Paragraph("Decision-boundary distance", h3))
                upgrade = distances.get("next_upgrade_label")
                downgrade = distances.get("next_downgrade_label")
                parts = []
                if upgrade:
                    parts.append(
                        f"{_fmt_num(distances.get('next_upgrade_points'), 2)} points to {upgrade}"
                    )
                if downgrade:
                    parts.append(
                        f"{_fmt_num(distances.get('next_downgrade_points'), 2)} points above {downgrade}"
                    )
                if _object_field(rec, "near_boundary", False):
                    parts.append("near-boundary warning is active")
                story.append(Paragraph("; ".join(parts) + ".", body))
            story.append(
                Paragraph(
                    f"Label publication: {_object_field(rec, 'label_policy_reason', 'Raw label published.')}",
                    small,
                )
            )
            run_diff = _object_field(rec, "run_diff")
            if run_diff is not None:
                changed_inputs = ", ".join(_object_field(run_diff, "changed_inputs", []) or []) or "none"
                story.append(Paragraph("Change since preceding evidence observation", h3))
                story.append(
                    Paragraph(
                        f"Score delta: {_fmt_num(_object_field(run_diff, 'score_delta'), 2)}; "
                        f"changed inputs: {changed_inputs}; "
                        f"raw label changed: {_object_field(run_diff, 'raw_label_changed', False)}; "
                        f"published label changed: {_object_field(run_diff, 'published_label_changed', False)}.",
                        body,
                    )
                )

        # references
        if references:
            story.append(Paragraph("References", h3))
            for index, (source, title, published, url) in enumerate(references, start=1):
                if url:
                    story.append(
                        Paragraph(
                            f"[{index}] {source} ({published}) — {title} — "
                            f'<link href="{url}" color="blue">{url}</link>',
                            small,
                        )
                    )
                else:
                    story.append(Paragraph(f"[{index}] {source} ({published}) — {title}", small))

    # ------------------------------------------------------------------ appendix
    story.append(PageBreak())
    story.append(Paragraph("Methodology, Diagnostics, and Disclaimer", h1))
    story.append(Paragraph("Data sources", h2))
    story.append(
        Paragraph(
            "Fundamental statements and market prices: yfinance (Yahoo Finance). News and web "
            "sentiment sources: Exa web search, Yahoo Finance news, and any additional feeders "
            "listed per ticker above, each item linked in the References. Macro regime inputs: "
            "index and volatility prices plus FRED/RBI macro series where configured. All facts "
            "are as of the run date; statement age per ticker is noted in its section.",
            body,
        )
    )
    story.append(Paragraph("Scoring and confidence policy", h2))
    story.append(
        Paragraph(
            "The combined score is the bounded sum of the printed contribution waterfall. "
            "Analysis confidence uses two separate axes: evidence sufficiency and signal agreement. "
            "Its five-level lookup is an internal, versioned policy and is not a calibrated forecast "
            "probability. Long-term published labels may use an evidence-aware stability band; the "
            "raw score and raw label remain printed for audit.",
            body,
        )
    )
    story.append(Paragraph("AI-tool usage and reproducibility", h2))
    story.append(
        Paragraph(
            "Local language models may classify or explain news when enabled. Scoring-related calls "
            "use pinned generation parameters and cached verdicts. The run manifest freezes scoring "
            f"inputs and policy versions. Manifest digest: {state.get('manifest_digest', 'not captured')}.",
            body,
        )
    )
    if diagnostics:
        story.append(Paragraph("Run diagnostics", h2))
        for item in diagnostics:
            story.append(Paragraph(f"• {item}", small))
    if errors:
        story.append(Paragraph("Errors", h2))
        for ticker, messages in errors.items():
            for message in messages:
                story.append(Paragraph(f"• {ticker}: {message}", small))
    story.append(Paragraph("Disclaimer", h2))
    story.append(
        Paragraph(
            "This document is generated for research and information purposes only. It presents "
            "model scores together with the underlying evidence so that you can make your own "
            "assessment. It is not investment advice, and no buy, sell, or hold action is "
            "recommended. Verify cited sources before acting on any information.",
            small,
        )
    )

    def _page_footer(canvas, doc) -> None:
        canvas.saveState()
        canvas.setFont(body_font, 7)
        canvas.setFillColor(colors.HexColor("#64748b"))
        canvas.drawString(15 * mm, 8 * mm, f"StockStartAI research report — {state.get('run_id', '')}")
        canvas.drawRightString(A4[0] - 15 * mm, 8 * mm, f"Page {doc.page}")
        canvas.restoreState()

    document = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"StockStartAI Report {state.get('run_id', '')}",
        author="StockStartAI",
    )
    document.build(story, onFirstPage=_page_footer, onLaterPages=_page_footer)
    return output_path
