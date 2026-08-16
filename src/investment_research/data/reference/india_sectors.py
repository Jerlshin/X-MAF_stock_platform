"""Shared India sector taxonomy for training, runtime ingestion, and reports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


UNCLASSIFIED_SECTOR = "Sector not classified"
TRAINING_UNKNOWN_SECTOR = "Unknown"

INDIA_SECTOR_ALIASES = {
    "technology": "Information Technology",
    "information technology": "Information Technology",
    "software": "Information Technology",
    "it services": "Information Technology",
    "computers software": "Information Technology",
    "it": "Information Technology",
    "financial services": "Banks",
    "financial service": "Banks",
    "finance": "Banks",
    "nbfc": "Banks",
    "private sector bank": "Banks",
    "public sector bank": "Banks",
    "banks": "Banks",
    "banking": "Banks",
    "bank": "Banks",
    "healthcare": "Pharmaceuticals",
    "health care": "Pharmaceuticals",
    "healthcare services": "Pharmaceuticals",
    "healthcare equipment": "Pharmaceuticals",
    "pharmaceuticals": "Pharmaceuticals",
    "pharma": "Pharmaceuticals",
    "consumer defensive": "FMCG",
    "consumer staples": "FMCG",
    "fast moving consumer goods": "FMCG",
    "consumer goods": "FMCG",
    "food products": "FMCG",
    "beverages": "FMCG",
    "fmcg": "FMCG",
    "consumer cyclical": "Automobiles",
    "consumer discretionary": "Automobiles",
    "automobiles": "Automobiles",
    "automobile and auto components": "Automobiles",
    "auto components": "Automobiles",
    "auto": "Automobiles",
    "energy": "Energy",
    "oil gas & consumable fuels": "Energy",
    "oil gas and consumable fuels": "Energy",
    "oil & gas": "Energy",
    "electric utilities": "Energy",
    "power": "Energy",
    "utilities": "Energy",
    "basic materials": "Metals",
    "materials": "Metals",
    "metals & mining": "Metals",
    "metals and mining": "Metals",
    "mining": "Metals",
    "cement": "Metals",
    "cement & cement products": "Metals",
    "construction materials": "Metals",
    "metals": "Metals",
    "real estate": "Realty",
    "realty": "Realty",
    "construction": "Construction",
    "construction & engineering": "Construction",
    "capital goods": "Capital Goods",
    "industrials": "Capital Goods",
    "industrial manufacturing": "Capital Goods",
    "consumer durables": "Consumer Durables",
    "services": "Services",
    "consumer services": "Services",
    "telecommunication": "Telecom",
    "telecom": "Telecom",
    "media entertainment & publication": "Media",
    "media entertainment and publication": "Media",
    "media": "Media",
    "textiles": "Textiles",
    "chemicals": "Chemicals",
    "diversified": "Diversified",
}

CANONICAL_INDIA_SECTORS = frozenset(INDIA_SECTOR_ALIASES.values())


def _normalized(value: object) -> str:
    text = str(value or "").strip().lower()
    for character in (",", "/", "-", "(", ")"):
        text = text.replace(character, " ")
    return " ".join(text.split())


def canonicalize_india_sector(
    sector: object,
    *,
    unknown_label: str = TRAINING_UNKNOWN_SECTOR,
) -> str:
    """Map a provider sector/industry label into the shared canonical set."""

    text = str(sector or "").strip()
    if not text or text.upper() in {"UNKNOWN", "UNCLASSIFIED", "N/A", "NA", "NONE"}:
        return unknown_label
    if text in CANONICAL_INDIA_SECTORS:
        return text
    lowered = _normalized(text)
    direct = INDIA_SECTOR_ALIASES.get(lowered)
    if direct:
        return direct
    # Prefer the longest reviewed alias so a specific industry phrase wins over
    # a shorter token contained within it.
    for alias in sorted(INDIA_SECTOR_ALIASES, key=len, reverse=True):
        if alias and f" {alias} " in f" {lowered} ":
            return INDIA_SECTOR_ALIASES[alias]
    return unknown_label


@dataclass(frozen=True)
class SectorResolution:
    sector: str
    source: str
    raw_value: str = ""

    @property
    def classified(self) -> bool:
        return self.sector != UNCLASSIFIED_SECTOR


def resolve_india_sector(
    *,
    pit_sectors: Iterable[object] = (),
    provider_sectors: Iterable[object] = (),
    industries: Iterable[object] = (),
) -> SectorResolution:
    """Resolve in PIT → provider sector → reviewed industry order."""

    for source, candidates in (
        ("pit_symbol_or_membership", pit_sectors),
        ("provider_sector", provider_sectors),
        ("industry_mapping", industries),
    ):
        for candidate in candidates:
            resolved = canonicalize_india_sector(
                candidate,
                unknown_label=UNCLASSIFIED_SECTOR,
            )
            if resolved != UNCLASSIFIED_SECTOR:
                return SectorResolution(resolved, source, str(candidate or "").strip())
    return SectorResolution(UNCLASSIFIED_SECTOR, "unclassified")


__all__ = [
    "CANONICAL_INDIA_SECTORS",
    "INDIA_SECTOR_ALIASES",
    "SectorResolution",
    "TRAINING_UNKNOWN_SECTOR",
    "UNCLASSIFIED_SECTOR",
    "canonicalize_india_sector",
    "resolve_india_sector",
]
