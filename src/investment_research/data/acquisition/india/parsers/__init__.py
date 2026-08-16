"""Pure IndianAPI response parsers.

Every function here is side-effect free: payload in, records and warnings out.
That keeps them testable against captured fixtures with no client, no database
and no network, and it means a parser change can be replayed over stored raw
payloads without spending provider credits.
"""
from investment_research.data.acquisition.india.parsers.normalized import (
    CompanyBundle,
    ParseResult,
    parse_analyst,
    parse_company,
    parse_evidence,
    parse_historical_series,
    parse_historical_stats,
    parse_indices,
    parse_live_quotes,
    parse_movers,
    parse_statement,
)
from investment_research.data.acquisition.india.parsers.nse_indices import parse_nse_index_history
from investment_research.data.acquisition.india.parsers.rbi_macro import parse_rbi_macro

__all__ = [
    "CompanyBundle", "ParseResult", "parse_analyst", "parse_company", "parse_evidence",
    "parse_historical_series", "parse_historical_stats", "parse_indices", "parse_live_quotes",
    "parse_nse_index_history",
    "parse_rbi_macro",
    "parse_movers", "parse_statement",
]
