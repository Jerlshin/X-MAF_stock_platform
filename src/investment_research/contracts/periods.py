"""Reporting-basis and provenance vocabulary for fundamental statements.

These names cross layers: the data ladder writes them, the scoring layer reads
them to weight statement freshness, and the report renders them. They lived in
`data/fundamental/interim_overlay.py`, which meant the scoring layer had to
import a data-access module to learn what "audited annual" is called — one of
the named forbidden dependencies (plan §10.3 R5).

Values are unchanged. They are serialized into snapshots and manifests, so
altering one is a data-contract change, not a rename.
"""

from __future__ import annotations

from typing import Final

#: The effective statement basis a scored value was derived from.
BASIS_ANNUAL: Final = "audited_annual"
BASIS_INTERIM: Final = "unaudited_interim_ttm"
BASIS_OPERATOR_IMPORT: Final = "operator_imported_annual"

#: Multiplier applied to the statement-freshness confidence component when the
#: effective view is unaudited interim data rather than an audited annual
#: statement. Fresher, but not equivalent evidence.
INTERIM_BASIS_CONFIDENCE_FACTOR: Final = 0.90

#: The provenance vocabulary for the whole fundamental data ladder. Every
#: scored value names one of these, so no substitution anywhere in the ladder
#: is silent.
SOURCE_ANNUAL: Final = "yfinance:annual"
SOURCE_TTM: Final = "yfinance:quarterly_ttm"
SOURCE_POINT: Final = "yfinance:quarterly_point"
SOURCE_OPERATOR_IMPORT: Final = "screener_import:annual"

#: Evidence tiers, strongest first.
TIER_ANNUAL: Final = 1  # primary provider, audited annual statements
TIER_INTERIM: Final = 2  # same provider, unaudited quarterly / TTM
TIER_OPERATOR_IMPORT: Final = 3  # authorized operator-supplied file

__all__ = [
    "BASIS_ANNUAL",
    "BASIS_INTERIM",
    "BASIS_OPERATOR_IMPORT",
    "INTERIM_BASIS_CONFIDENCE_FACTOR",
    "SOURCE_ANNUAL",
    "SOURCE_OPERATOR_IMPORT",
    "SOURCE_POINT",
    "SOURCE_TTM",
    "TIER_ANNUAL",
    "TIER_INTERIM",
    "TIER_OPERATOR_IMPORT",
]
