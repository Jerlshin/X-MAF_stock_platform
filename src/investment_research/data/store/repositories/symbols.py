"""Symbol-master repository."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import Engine, or_, select

from investment_research.data.store.engine import get_engine, session_scope
from investment_research.data.store.models import Symbol
from investment_research.data.store.records import SymbolRecord


def _record(row: Symbol) -> SymbolRecord:
    return SymbolRecord(
        symbol=row.symbol,
        nse_symbol=row.nse_symbol,
        exchange=row.exchange,
        bse_code=row.bse_code,
        isin=row.isin,
        indian_api_id=row.indian_api_id,
        company_name=row.company_name,
        aliases=tuple(row.aliases or ()),
        sector=row.sector,
        industry=row.industry,
        active_from=row.active_from,
        active_to=row.active_to,
        is_active=row.is_active,
    )


class SymbolRepository:
    def __init__(self, engine: Engine | None = None) -> None:
        self.engine = engine or get_engine()

    def upsert(self, records: Iterable[SymbolRecord]) -> int:
        changed = 0
        with session_scope(self.engine) as session:
            for raw in records:
                item = raw.normalized()
                row = session.get(Symbol, item.symbol)
                values = {
                    "exchange": item.exchange,
                    "nse_symbol": item.nse_symbol,
                    "bse_code": item.bse_code,
                    "isin": item.isin,
                    "indian_api_id": item.indian_api_id,
                    "company_name": item.company_name,
                    "aliases": list(item.aliases),
                    "sector": item.sector,
                    "industry": item.industry,
                    "active_from": item.active_from,
                    "active_to": item.active_to,
                    "is_active": item.is_active,
                }
                if row is None:
                    session.add(Symbol(symbol=item.symbol, **values))
                    changed += 1
                    continue
                if any(getattr(row, key) != value for key, value in values.items()):
                    for key, value in values.items():
                        setattr(row, key, value)
                    changed += 1
        return changed

    def resolve(self, identifier: str) -> SymbolRecord | None:
        needle = identifier.strip().upper()
        if needle.endswith(".NS"):
            needle = needle[:-3]
        with session_scope(self.engine) as session:
            statement = select(Symbol).where(
                or_(
                    Symbol.symbol == needle,
                    Symbol.nse_symbol == needle,
                    Symbol.bse_code == needle,
                    Symbol.isin == needle,
                    Symbol.indian_api_id == identifier.strip(),
                )
            )
            row = session.scalar(statement)
            if row is not None:
                return _record(row)
            # JSON comparison remains outside SQL so this path stays portable.
            for candidate in session.scalars(select(Symbol)):
                if needle in {str(value).strip().upper() for value in candidate.aliases or []}:
                    return _record(candidate)
        return None


__all__ = ["SymbolRepository"]
