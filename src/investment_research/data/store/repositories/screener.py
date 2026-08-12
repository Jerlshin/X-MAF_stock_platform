"""Cached screener materialization and validated server-side queries."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Engine, and_, func, or_, select

from investment_research.data.store.base import ensure_utc, utc_now
from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import (
    Announcement,
    CompanySnapshot,
    CorporateAction,
    LiveQuote,
    PriceBar,
    ScreenerSnapshot,
    ShareholdingPattern,
    Symbol,
)


ALLOWED_SORTS = frozenset({
    "symbol", "price", "change_percent", "volume", "relative_volume", "market_cap",
    "pe_ratio", "pb_ratio", "roe", "debt_to_equity", "promoter_pledged_percentage",
    "distance_52w_high_percent", "snapshot_at",
})


class ScreenerRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def materialize(self, *, snapshot_at: datetime | None = None, stale_after_seconds: int = 300) -> int:
        moment = ensure_utc(snapshot_at or utc_now())
        trailing = moment - timedelta(days=370)
        with session_scope(self.engine) as session:
            symbols = {row.symbol: row for row in session.scalars(select(Symbol).where(Symbol.is_active.is_(True)))}
            quotes: dict[str, LiveQuote] = {}
            for row in session.scalars(
                select(LiveQuote).where(LiveQuote.available_at <= moment).order_by(
                    LiveQuote.symbol, LiveQuote.observed_at.desc(), LiveQuote.fetched_at.desc()
                )
            ):
                quotes.setdefault(row.symbol, row)
            companies: dict[str, CompanySnapshot] = {}
            for row in session.scalars(
                select(CompanySnapshot).where(CompanySnapshot.available_at <= moment).order_by(
                    CompanySnapshot.symbol, CompanySnapshot.observed_at.desc()
                )
            ):
                companies.setdefault(row.symbol, row)
            holdings: dict[str, dict[str, ShareholdingPattern]] = {}
            for row in session.scalars(
                select(ShareholdingPattern).where(ShareholdingPattern.available_at <= moment).order_by(
                    ShareholdingPattern.symbol, ShareholdingPattern.period_end.desc()
                )
            ):
                holdings.setdefault(row.symbol, {}).setdefault(row.holder_class.lower(), row)
            events: dict[str, set[str]] = {}
            for row in session.scalars(select(CorporateAction).where(
                CorporateAction.available_at <= moment,
                CorporateAction.ex_date >= (moment - timedelta(days=30)).date(),
                CorporateAction.ex_date <= (moment + timedelta(days=90)).date(),
            )):
                events.setdefault(row.symbol, set()).add(f"action:{row.action_type.strip().lower()}")
            for row in session.scalars(select(Announcement).where(
                Announcement.available_at <= moment,
                Announcement.published_at >= moment - timedelta(days=30),
                Announcement.published_at <= moment,
            )):
                events.setdefault(row.symbol, set()).add(f"announcement:{row.category.strip().lower()}")
            bar_stats = {
                row.symbol: row
                for row in session.execute(
                    select(
                        PriceBar.symbol,
                        func.max(PriceBar.high).label("high_52w"),
                        func.min(PriceBar.low).label("low_52w"),
                        func.avg(PriceBar.volume).label("avg_volume"),
                    ).where(
                        PriceBar.interval == "1d", PriceBar.bar_at >= trailing, PriceBar.bar_at <= moment,
                        PriceBar.available_at <= moment,
                    ).group_by(PriceBar.symbol)
                )
            }
            latest_bar_at = select(
                PriceBar.symbol.label("symbol"), func.max(PriceBar.bar_at).label("bar_at")
            ).where(
                PriceBar.interval == "1d", PriceBar.bar_at <= moment, PriceBar.available_at <= moment,
            ).group_by(PriceBar.symbol).subquery()
            latest_bars = {
                row.symbol: row
                for row in session.scalars(select(PriceBar).join(
                    latest_bar_at,
                    and_(PriceBar.symbol == latest_bar_at.c.symbol, PriceBar.bar_at == latest_bar_at.c.bar_at),
                ).where(PriceBar.interval == "1d"))
            }

            changed = 0
            for symbol, symbol_row in symbols.items():
                quote = quotes.get(symbol)
                company = companies.get(symbol)
                stats = bar_stats.get(symbol)
                if quote is None and stats is None:
                    continue
                price = quote.ltp if quote and quote.ltp is not None else quote.provider_close if quote else None
                if price is None:
                    latest_bar = latest_bars.get(symbol)
                    price = latest_bar.close if latest_bar else None
                    volume = latest_bar.volume if latest_bar else None
                    change_percent = (
                        (latest_bar.close - latest_bar.previous_close) / latest_bar.previous_close * 100
                        if latest_bar and latest_bar.previous_close else None
                    )
                    price_at = latest_bar.bar_at if latest_bar else None
                else:
                    volume = quote.volume
                    change_percent = quote.change_percent
                    price_at = quote.observed_at
                average_volume = float(stats.avg_volume) if stats and stats.avg_volume is not None else None
                relative_volume = float(volume) / average_volume if volume is not None and average_volume else None
                high_52w = float(stats.high_52w) if stats and stats.high_52w is not None else None
                low_52w = float(stats.low_52w) if stats and stats.low_52w is not None else None
                group = holdings.get(symbol, {})
                promoter = group.get("promoters") or group.get("promoter")
                fii = group.get("fiis") or group.get("fii")
                dii = group.get("diis") or group.get("dii")
                age_seconds = (moment - ensure_utc(price_at)).total_seconds() if price_at else None
                values = {
                    "price": price, "change_percent": change_percent, "volume": volume,
                    "relative_volume": relative_volume,
                    "market_cap": company.market_cap if company else None,
                    "pe_ratio": company.pe_ratio if company else None, "pb_ratio": company.pb_ratio if company else None,
                    "roe": company.roe if company else None, "debt_to_equity": company.debt_to_equity if company else None,
                    "dividend_yield": company.dividend_yield if company else None,
                    "promoter_percentage": promoter.percentage if promoter else None,
                    "promoter_pledged_percentage": promoter.pledged_percentage if promoter else None,
                    "fii_percentage": fii.percentage if fii else None, "dii_percentage": dii.percentage if dii else None,
                    "distance_52w_high_percent": ((price / high_52w - 1) * 100) if price is not None and high_52w else None,
                    "distance_52w_low_percent": ((price / low_52w - 1) * 100) if price is not None and low_52w else None,
                    "sector": symbol_row.sector, "industry": symbol_row.industry,
                    "event_flags": sorted(events.get(symbol, ())),
                    "freshness": {
                        "price_observed_at": price_at.isoformat() if price_at else None,
                        "price_age_seconds": age_seconds,
                        "company_observed_at": company.observed_at.isoformat() if company else None,
                        "stale_after_seconds": stale_after_seconds,
                    },
                    "quality_flags": [],
                    "stale": age_seconds is None or age_seconds > stale_after_seconds,
                }
                row = session.scalar(select(ScreenerSnapshot).where(
                    ScreenerSnapshot.symbol == symbol, ScreenerSnapshot.snapshot_at == moment,
                ))
                if row is None:
                    session.add(ScreenerSnapshot(symbol=symbol, snapshot_at=moment, **values)); changed += 1
                elif any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items(): setattr(row, key, value)
                    changed += 1
            return changed

    def query(
        self,
        *,
        filters: dict[str, Any] | None = None,
        sort: str = "symbol",
        order: str = "asc",
        page: int = 1,
        page_size: int = 50,
        known_by: datetime | None = None,
    ) -> dict[str, Any]:
        if sort not in ALLOWED_SORTS:
            raise ValueError(f"unsupported screener sort: {sort}")
        if order not in {"asc", "desc"}:
            raise ValueError("order must be 'asc' or 'desc'")
        if page < 1 or not 1 <= page_size <= 200:
            raise ValueError("page must be positive and page_size must be between 1 and 200")
        boundary = ensure_utc(known_by or utc_now())
        latest_at = select(func.max(ScreenerSnapshot.snapshot_at)).where(
            ScreenerSnapshot.snapshot_at <= boundary
        ).scalar_subquery()
        conditions = [ScreenerSnapshot.snapshot_at == latest_at]
        values = dict(filters or {})
        search = str(values.pop("q", "") or "").strip().upper()
        sector = str(values.pop("sector", "") or "").strip()
        event = str(values.pop("event", "") or "").strip().lower()
        if search:
            pattern = f"%{search}%"
            conditions.append(or_(
                func.upper(ScreenerSnapshot.symbol).like(pattern),
                func.upper(func.coalesce(Symbol.company_name, "")).like(pattern),
            ))
        if sector:
            conditions.append(ScreenerSnapshot.sector == sector)
        aliases = {
            "price": ScreenerSnapshot.price, "change_percent": ScreenerSnapshot.change_percent,
            "volume": ScreenerSnapshot.volume, "relative_volume": ScreenerSnapshot.relative_volume,
            "market_cap": ScreenerSnapshot.market_cap, "pe_ratio": ScreenerSnapshot.pe_ratio,
            "pb_ratio": ScreenerSnapshot.pb_ratio, "roe": ScreenerSnapshot.roe,
            "debt_to_equity": ScreenerSnapshot.debt_to_equity,
            "promoter_pledged_percentage": ScreenerSnapshot.promoter_pledged_percentage,
            "distance_52w_high_percent": ScreenerSnapshot.distance_52w_high_percent,
        }
        for key, raw in values.items():
            if key.startswith("min_") and key[4:] in aliases and raw is not None:
                conditions.append(aliases[key[4:]] >= float(raw))
            elif key.startswith("max_") and key[4:] in aliases and raw is not None:
                conditions.append(aliases[key[4:]] <= float(raw))
            else:
                raise ValueError(f"unsupported screener filter: {key}")
        sort_columns = {"symbol": ScreenerSnapshot.symbol, "snapshot_at": ScreenerSnapshot.snapshot_at, **aliases}
        ordered = sort_columns[sort].asc() if order == "asc" else sort_columns[sort].desc()
        base = select(ScreenerSnapshot, Symbol.company_name).join(Symbol, Symbol.symbol == ScreenerSnapshot.symbol).where(*conditions)
        with session_scope(self.engine) as session:
            ordered_base = base.order_by(ordered.nulls_last(), ScreenerSnapshot.symbol)
            if event:
                # JSON-array membership differs across SQLite and PostgreSQL;
                # the snapshot universe is bounded (~4k rows), so exact
                # portable filtering is done after the indexed latest-snapshot
                # read while pagination and counts remain correct.
                matching = [
                    item for item in session.execute(ordered_base).all()
                    if event in {str(flag).lower() for flag in (item[0].event_flags or ())}
                ]
                total = len(matching)
                rows = matching[(page - 1) * page_size:page * page_size]
            else:
                total = session.scalar(select(func.count()).select_from(base.subquery())) or 0
                rows = session.execute(
                    ordered_base.limit(page_size).offset((page - 1) * page_size)
                ).all()
            items = []
            for row, name in rows:
                freshness = dict(row.freshness or {})
                dynamic_stale = bool(row.stale)
                observed_text = freshness.get("price_observed_at")
                stale_after = freshness.get("stale_after_seconds")
                if observed_text and stale_after is not None:
                    try:
                        observed_at = ensure_utc(datetime.fromisoformat(str(observed_text).replace("Z", "+00:00")))
                        dynamic_stale = dynamic_stale or (boundary - observed_at).total_seconds() > float(stale_after)
                    except (TypeError, ValueError):
                        dynamic_stale = True
                items.append({
                    "symbol": row.symbol, "ticker": f"{row.symbol}.NS", "name": name or row.symbol,
                    "snapshot_at": row.snapshot_at.isoformat(), "price": row.price,
                    "change_percent": row.change_percent, "volume": row.volume,
                    "relative_volume": row.relative_volume, "market_cap": row.market_cap,
                    "pe_ratio": row.pe_ratio, "pb_ratio": row.pb_ratio, "roe": row.roe,
                    "debt_to_equity": row.debt_to_equity, "dividend_yield": row.dividend_yield,
                    "promoter_percentage": row.promoter_percentage,
                    "promoter_pledged_percentage": row.promoter_pledged_percentage,
                    "fii_percentage": row.fii_percentage, "dii_percentage": row.dii_percentage,
                    "distance_52w_high_percent": row.distance_52w_high_percent,
                    "distance_52w_low_percent": row.distance_52w_low_percent,
                    "sector": row.sector, "industry": row.industry,
                    "event_flags": list(row.event_flags or ()), "freshness": freshness,
                    "quality_flags": list(row.quality_flags or ()), "stale": dynamic_stale,
                })
        return {"count": int(total), "page": page, "page_size": page_size, "items": items,
                "snapshot_at": items[0]["snapshot_at"] if items else None,
                "stale": any(item["stale"] for item in items)}


__all__ = ["ALLOWED_SORTS", "ScreenerRepository"]
