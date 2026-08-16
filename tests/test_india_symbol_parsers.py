"""Symbol-directory parsing and merge behaviour.

Fixtures mirror the shapes described in the IndianAPI OpenAPI document plus the
defensive alternatives the reader accepts, because `/static/all_stocks.json` has
not yet been confirmed against a live response.
"""

from __future__ import annotations

import unittest

from investment_research.data.acquisition.india.parsers.symbols import (
    build_aliases,
    merge_symbol_records,
    parse_all_stocks,
    parse_industry_search,
    unresolved_symbols,
)
from investment_research.data.store.records import SymbolRecord


INDUSTRY_SEARCH_PAYLOAD = [
    {
        "id": "S0003051",
        "commonName": "Tata Consultancy Services",
        "mgIndustry": "Software & Programming",
        "mgSector": "Technology",
        "stockType": "Equity",
        "exchangeCodeBse": "532540",
        "exchangeCodeNsi": "TCS",
        "bseRic": "TCS.BO",
        "nseRic": "TCS.NS",
    },
    {
        "id": "S0003022",
        "commonName": "Tata Motors Limited",
        "mgIndustry": "Auto & Truck Manufacturers",
        "mgSector": "Consumer Cyclical",
        "exchangeCodeBse": "500570",
        "exchangeCodeNsi": "TATAMOTORS",
        "nseRic": "TAMO.NS",
    },
]


class IndustrySearchTests(unittest.TestCase):
    def test_maps_every_documented_field(self) -> None:
        result = parse_industry_search(INDUSTRY_SEARCH_PAYLOAD)
        self.assertEqual(len(result.records), 2)

        tcs = result.records[0]
        self.assertEqual(tcs.symbol, "TCS")
        self.assertEqual(tcs.nse_symbol, "TCS")
        self.assertEqual(tcs.bse_code, "532540")
        self.assertEqual(tcs.indian_api_id, "S0003051")
        self.assertEqual(tcs.sector, "Technology")
        self.assertEqual(tcs.industry, "Software & Programming")
        self.assertEqual(tcs.company_name, "Tata Consultancy Services")

    def test_aliases_include_the_name_without_a_legal_suffix(self) -> None:
        result = parse_industry_search(INDUSTRY_SEARCH_PAYLOAD)
        motors = result.records[1].normalized()
        self.assertIn("TATA MOTORS LIMITED", motors.aliases)
        self.assertIn("TATA MOTORS", motors.aliases)

    def test_single_word_residue_is_not_promoted_to_an_alias(self) -> None:
        """"Reliance Limited" must not yield the over-broad alias "Reliance"."""

        aliases = build_aliases("Reliance Limited")
        self.assertIn("Reliance Limited", aliases)
        self.assertNotIn("Reliance", aliases)

    def test_no_alias_is_invented_beyond_supplied_names(self) -> None:
        aliases = {value.upper() for value in build_aliases("Tata Consultancy Services")}
        self.assertNotIn("TCS", aliases)


#: Verbatim entries from a live ``/static/all_stocks.json`` response
#: (2026-08-11). The keys are hyphenated, which no other IndianAPI surface uses
#: and which an earlier parser missed entirely — costing a 26-call fallback that
#: returned 312 symbols instead of one call returning 3,100.
ALL_STOCKS_LIVE_SAMPLE = [
    {"bse-code": "541400", "id": "S0000719", "name": "ZIM Laboratories", "nse-code": "ZIMLAB"},
    {"bse-code": "533095", "id": "S0000137", "name": "Bengal & Assam Company", "nse-code": "BENGALASM"},
    {"bse-code": "539097", "id": "S0000064", "name": "UR Sugar Industries", "nse-code": ""},
]


class LivePayloadShapeTests(unittest.TestCase):
    """Regression cover for the shapes actually observed in production."""

    def test_all_stocks_hyphenated_keys_are_mapped(self) -> None:
        result = parse_all_stocks(ALL_STOCKS_LIVE_SAMPLE)

        self.assertEqual([r.symbol for r in result.records], ["ZIMLAB", "BENGALASM"])
        first = result.records[0]
        self.assertEqual(first.indian_api_id, "S0000719")
        self.assertEqual(first.bse_code, "541400")
        self.assertEqual(first.company_name, "ZIM Laboratories")

    def test_bse_only_listing_is_counted_not_warned(self) -> None:
        """An empty ``nse-code`` with a BSE code is out of scope, not malformed."""

        result = parse_all_stocks(ALL_STOCKS_LIVE_SAMPLE)

        self.assertEqual(result.bse_only, 1)
        self.assertEqual(result.skipped, 0)
        self.assertFalse(
            any("no resolvable NSE symbol" in warning for warning in result.warnings),
            "BSE-only listings must not consume the warning budget",
        )

    def test_industry_search_null_nse_code_is_treated_as_bse_only(self) -> None:
        payload = [
            {
                "commonName": "Futuristic Offshore Services & Chemical Ltd",
                "exchangeCodeBse": "500154",
                "exchangeCodeNsi": None,
                "bseRic": "FOSC.BO",
                "id": "S0002013",
            }
        ]
        result = parse_industry_search(payload)
        self.assertEqual(result.records, ())
        self.assertEqual(result.bse_only, 1)
        self.assertEqual(result.skipped, 0)

    def test_null_sector_from_industry_search_does_not_become_a_string(self) -> None:
        """`mgSector` came back null for every live entry; it must stay absent."""

        payload = [
            {"exchangeCodeNsi": "LICI", "commonName": "Life Insurance Corporation of India",
             "id": "S0005253", "mgSector": None, "mgIndustry": None}
        ]
        record = parse_industry_search(payload).records[0]
        self.assertIsNone(record.sector)
        self.assertIsNone(record.industry)


class DefensiveShapeTests(unittest.TestCase):
    def test_accepts_a_data_wrapped_list(self) -> None:
        result = parse_all_stocks({"data": [{"symbol": "INFY", "companyName": "Infosys Limited"}]})
        self.assertEqual(result.records[0].symbol, "INFY")

    def test_accepts_a_symbol_keyed_map(self) -> None:
        result = parse_all_stocks({"WIPRO": {"companyName": "Wipro Limited", "isin": "INE075A01022"}})
        record = result.records[0]
        self.assertEqual(record.symbol, "WIPRO")
        self.assertEqual(record.isin, "INE075A01022")

    def test_accepts_a_bare_symbol_list(self) -> None:
        result = parse_all_stocks(["HDFCBANK", "ITC"])
        self.assertEqual([r.symbol for r in result.records], ["HDFCBANK", "ITC"])

    def test_strips_exchange_suffixes_from_symbols(self) -> None:
        result = parse_all_stocks([{"symbol": "SBIN.NS"}, {"symbol": "acc.bo"}])
        self.assertEqual([r.symbol for r in result.records], ["SBIN", "ACC"])

    def test_falls_back_to_the_nse_ric_when_no_symbol_field_exists(self) -> None:
        result = parse_industry_search([{"id": "S1", "nseRic": "TAMO.NS", "commonName": "Tata Motors"}])
        self.assertEqual(result.records[0].symbol, "TAMO")

    def test_unresolvable_entry_is_skipped_with_a_warning_not_guessed(self) -> None:
        result = parse_all_stocks([{"companyName": "Mystery Corp"}, {"symbol": "ITC"}])
        self.assertEqual([r.symbol for r in result.records], ["ITC"])
        self.assertEqual(result.skipped, 1)
        self.assertTrue(result.warnings)

    def test_duplicate_symbols_collapse_to_the_first_entry(self) -> None:
        result = parse_all_stocks([{"symbol": "ITC", "companyName": "ITC Limited"}, {"symbol": "ITC"}])
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.records[0].company_name, "ITC Limited")

    def test_placeholder_values_are_treated_as_absent(self) -> None:
        result = parse_all_stocks([{"symbol": "ITC", "isin": "null", "mgSector": "-"}])
        record = result.records[0]
        self.assertIsNone(record.isin)
        self.assertIsNone(record.sector)

    def test_empty_and_none_payloads_are_safe(self) -> None:
        self.assertEqual(parse_all_stocks(None).records, ())
        self.assertEqual(parse_all_stocks([]).records, ())
        self.assertTrue(parse_all_stocks([]).warnings)


class MergeTests(unittest.TestCase):
    def test_provider_enriches_a_bhavcopy_symbol_without_blanking_isin(self) -> None:
        existing = SymbolRecord(symbol="TCS", nse_symbol="TCS", isin="INE467B01029", aliases=("TCS.NS",))
        incoming = SymbolRecord(
            symbol="TCS",
            nse_symbol="TCS",
            indian_api_id="S0003051",
            company_name="Tata Consultancy Services",
            sector="Technology",
            aliases=("Tata Consultancy Services",),
        )

        merged = merge_symbol_records(existing, incoming)

        self.assertEqual(merged.isin, "INE467B01029", "provider silence must not erase bhavcopy ISIN")
        self.assertEqual(merged.indian_api_id, "S0003051")
        self.assertEqual(merged.sector, "Technology")
        self.assertIn("TCS.NS", merged.aliases)
        self.assertIn("TATA CONSULTANCY SERVICES", merged.aliases)

    def test_provider_described_attributes_refresh_on_every_sync(self) -> None:
        """A sector reclassification must land rather than freeze at first sight."""

        existing = SymbolRecord(symbol="ITC", nse_symbol="ITC", sector="Consumer Staples")
        incoming = SymbolRecord(symbol="ITC", nse_symbol="ITC", sector="Tobacco", industry="Cigarettes")
        merged = merge_symbol_records(existing, incoming)
        self.assertEqual(merged.sector, "Tobacco")
        self.assertEqual(merged.industry, "Cigarettes")

    def test_exchange_filed_isin_is_never_overwritten_by_the_provider(self) -> None:
        existing = SymbolRecord(symbol="ITC", nse_symbol="ITC", isin="INE154A01025")
        incoming = SymbolRecord(symbol="ITC", nse_symbol="ITC", isin="INE000X99999")
        self.assertEqual(merge_symbol_records(existing, incoming).isin, "INE154A01025")

    def test_provider_attribute_absence_never_blanks_a_known_value(self) -> None:
        existing = SymbolRecord(symbol="ITC", nse_symbol="ITC", sector="Consumer Staples")
        incoming = SymbolRecord(symbol="ITC", nse_symbol="ITC")
        self.assertEqual(merge_symbol_records(existing, incoming).sector, "Consumer Staples")

    def test_merge_without_an_existing_row_returns_the_incoming_record(self) -> None:
        incoming = SymbolRecord(symbol="NEW", nse_symbol="NEW", company_name="New Co")
        self.assertEqual(merge_symbol_records(None, incoming).symbol, "NEW")


class CoverageTests(unittest.TestCase):
    def test_reports_known_symbols_the_directory_did_not_describe(self) -> None:
        parsed = parse_industry_search(INDUSTRY_SEARCH_PAYLOAD).records
        missing = unresolved_symbols(["TCS", "TATAMOTORS", "SOMEOLDCO"], parsed)
        self.assertEqual(missing, ("SOMEOLDCO",))


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
