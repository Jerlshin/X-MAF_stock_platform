"""Resumable bulk import from normalized NSE bhavcopy Parquet into the India DB."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import Engine, case, func, select

from investment_research.data.store.base import utc_now
from investment_research.data.store.models import PriceBar, Symbol
from investment_research.data.store.repositories.operations import OperationsRepository


PRIMARY_BHAVCOPY_SOURCE_RANK = 100
SEC_BHAVDATA_OHLC_SOURCE_RANK = 80
SECONDARY_SOURCE_RANK = 10
PARSER_VERSION = "nse-bhavcopy-v1"
IST = timezone(timedelta(hours=5, minutes=30))
ProgressCallback = Callable[[dict[str, Any]], None]

PRICE_COLUMNS = (
    "date",
    "symbol",
    "isin",
    "open",
    "high",
    "low",
    "close",
    "adj_open",
    "adj_high",
    "adj_low",
    "adj_close",
    "prev_close",
    "volume",
    "turnover",
    "delivery_qty",
    "delivery_pct",
    "source",
)


def file_fingerprint(path: Path) -> dict[str, Any]:
    resolved = path.expanduser().resolve()
    stat = resolved.stat()
    return {
        "path": str(resolved),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _parquet_file(path: Path):
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:  # pragma: no cover - pandas parquet installs normally include it
        raise RuntimeError("pyarrow is required for checkpointed bhavcopy imports") from exc
    return pq.ParquetFile(path)


def parquet_row_count(path: Path) -> int:
    return int(_parquet_file(path).metadata.num_rows)


def verify_price_store(path: Path, *, batch_size: int = 50_000) -> dict[str, Any]:
    """Scan the normalized price artifact and reject incomplete or invalid OHLC."""

    parquet = _parquet_file(path)
    required = {"date", "symbol", "open", "high", "low", "close"}
    missing = sorted(required - set(parquet.schema.names))
    if missing:
        raise RuntimeError(f"normalized price store is missing columns: {missing}")
    total = int(parquet.metadata.num_rows)
    if total < 1:
        raise RuntimeError("normalized price store is empty")
    first_date: date | None = None
    last_date: date | None = None
    symbols: set[str] = set()
    scanned = 0
    for frame in _iter_batches(
        path,
        columns=("date", "symbol", "open", "high", "low", "close"),
        batch_size=batch_size,
    ):
        frame = frame.copy()
        frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
        for column in ("open", "high", "low", "close"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        if frame[["date", "symbol", "open", "high", "low", "close"]].isna().any(axis=None):
            raise RuntimeError("normalized price store contains null date/symbol/OHLC values")
        bad_bounds = (frame["high"] < frame[["open", "low", "close"]].max(axis=1)) | (
            frame["low"] > frame[["open", "high", "close"]].min(axis=1)
        )
        if bool(bad_bounds.any()):
            raise RuntimeError(
                f"normalized price store contains {int(bad_bounds.sum())} OHLC bound violations"
            )
        batch_first = frame["date"].min().date()
        batch_last = frame["date"].max().date()
        first_date = batch_first if first_date is None else min(first_date, batch_first)
        last_date = batch_last if last_date is None else max(last_date, batch_last)
        symbols.update(frame["symbol"].astype(str).str.strip().str.upper().tolist())
        scanned += len(frame)
    if scanned != total:
        raise RuntimeError(f"Parquet verification scanned {scanned} of {total} rows")
    return {
        "rows": total,
        "symbols": len(symbols),
        "first_date": first_date.isoformat() if first_date else None,
        "last_date": last_date.isoformat() if last_date else None,
        "fingerprint": file_fingerprint(path),
    }


def _iter_batches(path: Path, *, columns: tuple[str, ...], batch_size: int) -> Iterator[pd.DataFrame]:
    parquet = _parquet_file(path)
    available = set(parquet.schema.names)
    missing = sorted(set(columns) - available)
    if missing:
        raise ValueError(f"{path} is missing required columns: {missing}")
    for batch in parquet.iter_batches(batch_size=batch_size, columns=list(columns)):
        yield batch.to_pandas()


def _text(value: object) -> str | None:
    if value is None or pd.isna(value):
        return None
    normalized = str(value).strip()
    return normalized or None


def _number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    parsed = float(value)
    return parsed if math.isfinite(parsed) else None


def _membership_metadata(path: Path | None) -> dict[str, dict[str, Any]]:
    if path is None or not path.exists():
        return {}
    frame = pd.read_parquet(path)
    if frame.empty:
        return {}
    symbol_column = next(
        (column for column in ("nse_symbol", "symbol", "ticker") if column in frame.columns),
        None,
    )
    if symbol_column is None:
        return {}
    frame = frame.copy()
    frame["_symbol"] = (
        frame[symbol_column]
        .astype(str)
        .str.strip()
        .str.upper()
        .str.removesuffix(".NS")
    )
    if "effective_from" in frame.columns:
        frame["_effective_from"] = pd.to_datetime(frame["effective_from"], errors="coerce")
        frame = frame.sort_values("_effective_from")
    frame = frame.drop_duplicates("_symbol", keep="last")
    result: dict[str, dict[str, Any]] = {}
    for row in frame.to_dict("records"):
        symbol = str(row.get("_symbol") or "").strip()
        if not symbol:
            continue
        result[symbol] = {
            "company_name": _text(row.get("company_name")),
            "sector": _text(row.get("sector")),
            "industry": _text(row.get("industry")),
            "bse_code": _text(row.get("bse_code")),
        }
    return result


def _scan_symbols(
    price_path: Path,
    *,
    membership_path: Path | None,
    batch_size: int,
) -> list[dict[str, Any]]:
    symbol_isin: dict[str, str | None] = {}
    for frame in _iter_batches(price_path, columns=("symbol", "isin"), batch_size=batch_size):
        for symbol_value, isin_value in frame[["symbol", "isin"]].itertuples(index=False, name=None):
            symbol = str(symbol_value or "").strip().upper().removesuffix(".NS")
            if not symbol:
                continue
            isin = _text(isin_value)
            if isin:
                symbol_isin[symbol] = isin.upper()
            else:
                symbol_isin.setdefault(symbol, None)

    metadata = _membership_metadata(membership_path)
    claimed_isins: dict[str, str] = {}
    rows: list[dict[str, Any]] = []
    for symbol in sorted(symbol_isin):
        isin = symbol_isin[symbol]
        if isin and isin in claimed_isins and claimed_isins[isin] != symbol:
            isin = None
        elif isin:
            claimed_isins[isin] = symbol
        meta = metadata.get(symbol, {})
        rows.append(
            {
                "symbol": symbol,
                "exchange": "NSE",
                "nse_symbol": symbol,
                "bse_code": meta.get("bse_code"),
                "isin": isin,
                "indian_api_id": None,
                "company_name": meta.get("company_name"),
                "aliases": [f"{symbol}.NS"],
                "sector": meta.get("sector"),
                "industry": meta.get("industry"),
                "active_from": None,
                "active_to": None,
                "is_active": True,
            }
        )
    return rows


def _dialect_insert(engine: Engine, table, rows: list[dict[str, Any]]):  # type: ignore[no-untyped-def]
    if engine.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif engine.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:  # pragma: no cover - only configured dialects are supported
        raise RuntimeError(f"Unsupported ingestion database dialect: {engine.dialect.name}")
    return insert(table).values(rows)


def _upsert_symbols(engine: Engine, rows: list[dict[str, Any]], *, batch_size: int) -> None:
    table = Symbol.__table__
    for offset in range(0, len(rows), batch_size):
        chunk = rows[offset : offset + batch_size]
        statement = _dialect_insert(engine, table, chunk)
        excluded = statement.excluded
        statement = statement.on_conflict_do_update(
            index_elements=[table.c.symbol],
            set_={
                "exchange": excluded.exchange,
                "nse_symbol": excluded.nse_symbol,
                "bse_code": func.coalesce(excluded.bse_code, table.c.bse_code),
                "isin": func.coalesce(excluded.isin, table.c.isin),
                "indian_api_id": table.c.indian_api_id,
                "company_name": func.coalesce(excluded.company_name, table.c.company_name),
                "aliases": table.c.aliases,
                "sector": func.coalesce(excluded.sector, table.c.sector),
                "industry": func.coalesce(excluded.industry, table.c.industry),
                "active_from": func.coalesce(table.c.active_from, excluded.active_from),
                "active_to": table.c.active_to,
                "is_active": excluded.is_active,
            },
        )
        with engine.begin() as connection:
            connection.execute(statement)


def _eligible_value(table, excluded, column: str, eligible):  # type: ignore[no-untyped-def]
    return case(
        (eligible, func.coalesce(getattr(excluded, column), getattr(table.c, column))),
        else_=func.coalesce(getattr(table.c, column), getattr(excluded, column)),
    )


def _upsert_price_rows(engine: Engine, rows: list[dict[str, Any]]) -> None:
    table = PriceBar.__table__
    statement = _dialect_insert(engine, table, rows)
    excluded = statement.excluded
    ohlc_eligible = excluded.ohlc_source_rank >= table.c.ohlc_source_rank
    volume_eligible = excluded.volume_source_rank >= table.c.volume_source_rank
    delivery_eligible = excluded.delivery_source_rank >= table.c.delivery_source_rank
    updates = {
        column: _eligible_value(table, excluded, column, ohlc_eligible)
        for column in (
            "open",
            "high",
            "low",
            "close",
            "previous_close",
            "adjusted_open",
            "adjusted_high",
            "adjusted_low",
            "adjusted_close",
        )
    }
    updates.update(
        {
            column: _eligible_value(table, excluded, column, volume_eligible)
            for column in ("volume", "turnover")
        }
    )
    updates.update(
        {
            column: _eligible_value(table, excluded, column, delivery_eligible)
            for column in ("delivery_quantity", "delivery_percent")
        }
    )
    updates.update(
        {
            "ohlc_source_rank": case(
                (ohlc_eligible, excluded.ohlc_source_rank), else_=table.c.ohlc_source_rank
            ),
            "volume_source_rank": case(
                (volume_eligible, excluded.volume_source_rank), else_=table.c.volume_source_rank
            ),
            "delivery_source_rank": case(
                (delivery_eligible, excluded.delivery_source_rank), else_=table.c.delivery_source_rank
            ),
            "source": case((ohlc_eligible, excluded.source), else_=table.c.source),
            "source_record_id": case(
                (ohlc_eligible, excluded.source_record_id), else_=table.c.source_record_id
            ),
            "fetched_at": case((ohlc_eligible, excluded.fetched_at), else_=table.c.fetched_at),
            "available_at": case((ohlc_eligible, excluded.available_at), else_=table.c.available_at),
            "raw_payload_id": case(
                (ohlc_eligible, excluded.raw_payload_id), else_=table.c.raw_payload_id
            ),
            "parser_version": case(
                (ohlc_eligible, excluded.parser_version), else_=table.c.parser_version
            ),
            "parse_warnings": case(
                (ohlc_eligible, excluded.parse_warnings), else_=table.c.parse_warnings
            ),
            "is_provisional": case(
                (ohlc_eligible, excluded.is_provisional), else_=table.c.is_provisional
            ),
            # Source-quality flags describe the winning OHLC row. A later
            # primary bhavcopy must clear a provisional/gap-fill warning.
            "quality_flags": case(
                (ohlc_eligible, excluded.quality_flags), else_=table.c.quality_flags
            ),
        }
    )
    statement = statement.on_conflict_do_update(
        index_elements=[table.c.symbol, table.c.interval, table.c.bar_at],
        set_=updates,
    )
    with engine.begin() as connection:
        connection.execute(statement)


def _bar_row(row: dict[str, Any], *, fetched_at: datetime) -> dict[str, Any]:
    symbol = str(row.get("symbol") or "").strip().upper().removesuffix(".NS")
    observed = pd.Timestamp(row.get("date"))
    if not symbol or pd.isna(observed):
        raise ValueError("bhavcopy row has no symbol or date")
    values = {name: _number(row.get(name)) for name in ("open", "high", "low", "close")}
    if any(value is None for value in values.values()):
        raise ValueError(f"{symbol} {observed.date()} has incomplete OHLC")
    open_value = float(values["open"])
    high_value = float(values["high"])
    low_value = float(values["low"])
    close_value = float(values["close"])
    if high_value < max(open_value, low_value, close_value) or low_value > min(
        open_value, high_value, close_value
    ):
        raise ValueError(f"{symbol} {observed.date()} violates OHLC bounds")
    trade_date = observed.date()
    bar_at = datetime.combine(trade_date, time.min, tzinfo=timezone.utc)
    available_at = datetime.combine(trade_date, time(18, 30), tzinfo=IST).astimezone(timezone.utc)
    volume = _number(row.get("volume"))
    turnover = _number(row.get("turnover"))
    delivery_quantity = _number(row.get("delivery_qty"))
    delivery_percent = _number(row.get("delivery_pct"))
    source = (_text(row.get("source")) or "nse_bhavcopy").lower()
    primary_bhavcopy = source in {"nse_legacy_bhavcopy", "nse_udiff_bhavcopy", "nse_bhavcopy"}
    if primary_bhavcopy:
        ohlc_rank = PRIMARY_BHAVCOPY_SOURCE_RANK
        volume_rank = PRIMARY_BHAVCOPY_SOURCE_RANK if volume is not None or turnover is not None else 0
        quality_flags: list[str] = []
    elif source == "sec_bhavdata":
        # This official derived product remains useful for isolated gaps and is
        # authoritative for delivery, but it must not tie primary bhavcopy for
        # OHLC/volume precedence.
        ohlc_rank = SEC_BHAVDATA_OHLC_SOURCE_RANK
        volume_rank = SEC_BHAVDATA_OHLC_SOURCE_RANK if volume is not None or turnover is not None else 0
        quality_flags = ["PRIMARY_BHAVCOPY_OHLC_MISSING"]
    else:
        ohlc_rank = SECONDARY_SOURCE_RANK
        volume_rank = SECONDARY_SOURCE_RANK if volume is not None or turnover is not None else 0
        quality_flags = ["NON_PRIMARY_OHLC_SOURCE"]
    return {
        "symbol": symbol,
        "interval": "1d",
        "bar_at": bar_at,
        "open": open_value,
        "high": high_value,
        "low": low_value,
        "close": close_value,
        "previous_close": _number(row.get("prev_close")),
        "adjusted_open": _number(row.get("adj_open")),
        "adjusted_high": _number(row.get("adj_high")),
        "adjusted_low": _number(row.get("adj_low")),
        "adjusted_close": _number(row.get("adj_close")),
        "volume": volume,
        "turnover": turnover,
        "delivery_quantity": delivery_quantity,
        "delivery_percent": delivery_percent,
        "ohlc_source_rank": ohlc_rank,
        "volume_source_rank": volume_rank,
        "delivery_source_rank": (
            PRIMARY_BHAVCOPY_SOURCE_RANK
            if delivery_quantity is not None or delivery_percent is not None
            else 0
        ),
        "is_provisional": False,
        "quality_flags": quality_flags,
        "source": source,
        "source_record_id": f"nse:{trade_date.isoformat()}:{symbol}",
        "fetched_at": fetched_at,
        "available_at": available_at,
        "raw_payload_id": None,
        "parser_version": PARSER_VERSION,
        "parse_warnings": [],
    }


def import_bhavcopy_price_store(
    engine: Engine,
    price_path: Path,
    *,
    membership_path: Path | None = None,
    batch_size: int = 500,
    start_row: int = 0,
    progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Import official bars in committed batches and resume from ``start_row``."""

    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    total_rows = parquet_row_count(price_path)
    if not 0 <= start_row <= total_rows:
        raise ValueError("start_row is outside the Parquet row range")

    symbols = _scan_symbols(
        price_path,
        membership_path=membership_path,
        batch_size=max(batch_size, 5_000),
    )
    _upsert_symbols(engine, symbols, batch_size=min(batch_size, 500))

    fetched_at = utc_now()
    processed = 0
    imported = start_row
    batches = 0
    quality_flagged = 0
    operations = OperationsRepository(engine)
    for frame in _iter_batches(price_path, columns=PRICE_COLUMNS, batch_size=batch_size):
        batch_end = processed + len(frame)
        if batch_end <= start_row:
            processed = batch_end
            continue
        if start_row > processed:
            frame = frame.iloc[start_row - processed :]
        rows = [_bar_row(row, fetched_at=fetched_at) for row in frame.to_dict("records")]
        _upsert_price_rows(engine, rows)
        flagged = sum(1 for row in rows if "PRIMARY_BHAVCOPY_OHLC_MISSING" in row["quality_flags"])
        if flagged:
            quality_flagged += flagged
            operations.record_quality(
                dataset="price_bars", invariant="primary_bhavcopy_ohlc_present",
                severity="warning", decision="accept_with_flag",
                details={"rows": flagged, "source": "sec_bhavdata", "batch_end": batch_end},
            )
        imported += len(rows)
        processed = batch_end
        batches += 1
        snapshot = {
            "next_row": imported,
            "total_rows": total_rows,
            "batches_committed": batches,
            "symbols": len(symbols),
        }
        if progress is not None:
            progress(snapshot)

    return {
        "next_row": imported,
        "total_rows": total_rows,
        "batches_committed": batches,
        "symbols": len(symbols),
        "quality_flagged": quality_flagged,
        "complete": imported == total_rows,
    }


def verify_database_import(engine: Engine, price_path: Path) -> dict[str, Any]:
    expected_rows = parquet_row_count(price_path)
    with engine.connect() as connection:
        bar_rows = int(connection.scalar(select(func.count()).select_from(PriceBar)) or 0)
        symbol_rows = int(connection.scalar(select(func.count()).select_from(Symbol)) or 0)
        first_bar = connection.scalar(select(func.min(PriceBar.bar_at)))
        last_bar = connection.scalar(select(func.max(PriceBar.bar_at)))
    if bar_rows < expected_rows:
        raise RuntimeError(
            f"database verification failed: {bar_rows} price bars for {expected_rows} normalized rows"
        )
    if symbol_rows < 1:
        raise RuntimeError("database verification failed: symbols table is empty")
    return {
        "expected_price_rows": expected_rows,
        "database_price_rows": bar_rows,
        "database_symbols": symbol_rows,
        "first_bar": str(first_bar) if first_bar is not None else None,
        "last_bar": str(last_bar) if last_bar is not None else None,
    }


__all__ = [
    "PRIMARY_BHAVCOPY_SOURCE_RANK",
    "SEC_BHAVDATA_OHLC_SOURCE_RANK",
    "file_fingerprint",
    "import_bhavcopy_price_store",
    "parquet_row_count",
    "verify_database_import",
    "verify_price_store",
]
