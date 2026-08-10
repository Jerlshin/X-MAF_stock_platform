"""Read-only queries used by the India market-data test screener."""

from __future__ import annotations

import calendar
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import Engine, and_, case, func, or_, select
from sqlalchemy.orm import Session, aliased

from investment_research.data.store.models import PriceBar, Symbol


ScreenerSort = Literal[
    "symbol",
    "name",
    "close",
    "change_percent",
    "volume",
    "delivery_percent",
    "date",
]
SortOrder = Literal["asc", "desc"]
HistoryPeriod = Literal["1m", "3m", "6m", "1y", "3y", "5y", "max"]


def _number(value: Any) -> float | None:
    return float(value) if value is not None else None


def _iso_date(value: datetime | None) -> str | None:
    return value.date().isoformat() if value is not None else None


def _change(close: float, previous_close: float | None) -> tuple[float | None, float | None]:
    if previous_close is None:
        return None, None
    absolute = close - previous_close
    percent = absolute / previous_close * 100 if previous_close else None
    return absolute, percent


def _subtract_months(value: datetime, months: int) -> datetime:
    month_index = value.year * 12 + value.month - 1 - months
    year, zero_based_month = divmod(month_index, 12)
    month = zero_based_month + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def screener_metadata(engine: Engine) -> dict[str, Any]:
    """Return database coverage and the filters available to the UI."""

    with engine.connect() as connection:
        symbol_count = connection.execute(select(func.count(Symbol.symbol))).scalar_one()
        price_count, first_bar, last_bar = connection.execute(
            select(func.count(), func.min(PriceBar.bar_at), func.max(PriceBar.bar_at)).where(
                PriceBar.interval == "1d"
            )
        ).one()
        sector_rows = connection.execute(
            select(Symbol.sector, func.count(Symbol.symbol))
            .where(Symbol.sector.is_not(None), Symbol.sector != "")
            .group_by(Symbol.sector)
            .order_by(Symbol.sector)
        ).all()

    return {
        "market": "INDIA",
        "exchange": "NSE",
        "interval": "1d",
        "symbol_count": int(symbol_count),
        "price_bar_count": int(price_count),
        "first_date": _iso_date(first_bar),
        "last_date": _iso_date(last_bar),
        "sectors": [
            {"name": str(sector), "count": int(count)}
            for sector, count in sector_rows
        ],
    }


def screen_stocks(
    engine: Engine,
    *,
    query: str = "",
    sector: str = "",
    sort_by: ScreenerSort = "symbol",
    order: SortOrder = "asc",
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Return one latest daily price row per matching NSE symbol."""

    latest_bar = aliased(PriceBar)
    latest_dates = (
        select(
            PriceBar.symbol.label("symbol"),
            func.max(PriceBar.bar_at).label("bar_at"),
        )
        .where(PriceBar.interval == "1d")
        .group_by(PriceBar.symbol)
        .subquery()
    )
    change_percent = case(
        (
            and_(latest_bar.previous_close.is_not(None), latest_bar.previous_close != 0),
            (latest_bar.close - latest_bar.previous_close) / latest_bar.previous_close * 100,
        ),
        else_=None,
    ).label("change_percent")

    filters = []
    normalized_query = query.strip().upper()
    if normalized_query:
        pattern = f"%{normalized_query}%"
        filters.append(
            or_(
                func.upper(Symbol.symbol).like(pattern),
                func.upper(func.coalesce(Symbol.company_name, "")).like(pattern),
            )
        )
    if sector.strip():
        filters.append(Symbol.sector == sector.strip())

    join_condition = and_(
        latest_bar.symbol == latest_dates.c.symbol,
        latest_bar.interval == "1d",
        latest_bar.bar_at == latest_dates.c.bar_at,
    )
    statement = (
        select(
            Symbol.symbol,
            Symbol.company_name,
            Symbol.sector,
            Symbol.industry,
            latest_bar.bar_at,
            latest_bar.open,
            latest_bar.high,
            latest_bar.low,
            latest_bar.close,
            latest_bar.previous_close,
            latest_bar.volume,
            latest_bar.turnover,
            latest_bar.delivery_quantity,
            latest_bar.delivery_percent,
            latest_bar.source,
            change_percent,
        )
        .join(latest_dates, latest_dates.c.symbol == Symbol.symbol)
        .join(latest_bar, join_condition)
        .where(*filters)
    )

    order_columns = {
        "symbol": Symbol.symbol,
        "name": Symbol.company_name,
        "close": latest_bar.close,
        "change_percent": change_percent,
        "volume": latest_bar.volume,
        "delivery_percent": latest_bar.delivery_percent,
        "date": latest_bar.bar_at,
    }
    order_column = order_columns[sort_by]
    ordered = order_column.asc() if order == "asc" else order_column.desc()
    statement = statement.order_by(ordered.nulls_last(), Symbol.symbol).limit(limit).offset(offset)

    count_statement = select(func.count(Symbol.symbol)).where(*filters)
    with engine.connect() as connection:
        total = int(connection.execute(count_statement).scalar_one())
        rows = connection.execute(statement).all()

    stocks = []
    for row in rows:
        absolute_change, calculated_percent = _change(row.close, row.previous_close)
        stocks.append(
            {
                "symbol": row.symbol,
                "ticker": f"{row.symbol}.NS",
                "name": row.company_name or row.symbol,
                "sector": row.sector,
                "industry": row.industry,
                "date": _iso_date(row.bar_at),
                "open": _number(row.open),
                "high": _number(row.high),
                "low": _number(row.low),
                "close": _number(row.close),
                "previous_close": _number(row.previous_close),
                "change": _number(absolute_change),
                "change_percent": _number(
                    row.change_percent if row.change_percent is not None else calculated_percent
                ),
                "volume": _number(row.volume),
                "turnover": _number(row.turnover),
                "delivery_quantity": _number(row.delivery_quantity),
                "delivery_percent": _number(row.delivery_percent),
                "source": row.source,
            }
        )

    return {
        "market": "INDIA",
        "exchange": "NSE",
        "interval": "1d",
        "query": query.strip(),
        "sector": sector.strip() or None,
        "sort": sort_by,
        "order": order,
        "limit": limit,
        "offset": offset,
        "count": total,
        "stocks": stocks,
    }


def stock_history(
    engine: Engine,
    symbol: str,
    *,
    period: HistoryPeriod = "6m",
) -> dict[str, Any] | None:
    """Return an OHLCV series ending at the latest stored bar for one symbol."""

    normalized_symbol = symbol.strip().upper().removesuffix(".NS")
    with Session(engine) as session:
        symbol_row = session.execute(
            select(Symbol.symbol, Symbol.company_name, Symbol.sector, Symbol.industry).where(
                Symbol.symbol == normalized_symbol
            )
        ).one_or_none()
        if symbol_row is None:
            return None

        latest_at = session.execute(
            select(func.max(PriceBar.bar_at)).where(
                PriceBar.symbol == normalized_symbol,
                PriceBar.interval == "1d",
            )
        ).scalar_one()
        if latest_at is None:
            return None

        period_months = {"1m": 1, "3m": 3, "6m": 6, "1y": 12, "3y": 36, "5y": 60}
        start_at = _subtract_months(latest_at, period_months[period]) if period != "max" else None
        statement = select(PriceBar).where(
            PriceBar.symbol == normalized_symbol,
            PriceBar.interval == "1d",
        )
        if start_at is not None:
            statement = statement.where(PriceBar.bar_at >= start_at)
        rows = session.scalars(statement.order_by(PriceBar.bar_at)).all()

    bars = [
        {
            "date": _iso_date(row.bar_at),
            "open": _number(row.open),
            "high": _number(row.high),
            "low": _number(row.low),
            "close": _number(row.close),
            "previous_close": _number(row.previous_close),
            "volume": _number(row.volume),
            "turnover": _number(row.turnover),
            "delivery_quantity": _number(row.delivery_quantity),
            "delivery_percent": _number(row.delivery_percent),
            "source": row.source,
        }
        for row in rows
    ]
    return {
        "market": "INDIA",
        "exchange": "NSE",
        "symbol": symbol_row.symbol,
        "ticker": f"{symbol_row.symbol}.NS",
        "name": symbol_row.company_name or symbol_row.symbol,
        "sector": symbol_row.sector,
        "industry": symbol_row.industry,
        "interval": "1d",
        "period": period,
        "count": len(bars),
        "first_date": bars[0]["date"] if bars else None,
        "last_date": bars[-1]["date"] if bars else None,
        "bars": bars,
    }


__all__ = [
    "HistoryPeriod",
    "ScreenerSort",
    "SortOrder",
    "screen_stocks",
    "screener_metadata",
    "stock_history",
]
