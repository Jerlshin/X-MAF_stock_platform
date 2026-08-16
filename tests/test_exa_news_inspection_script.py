import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from investment_research.data.evidence.store import NewsArticle, NewsStore
from scripts.inspect_exa_news_pipeline import (
    _article_payload,
    _fetch_log_entries,
    _generate_news_summary,
    _write_markdown_summary,
    build_parser,
)


NOW = datetime(2026, 7, 23, 12, 0, tzinfo=timezone.utc)


class FakeSummaryClient:
    model = "summary-model"
    temperature = 0.15
    max_tokens = 260
    timeout_seconds = 30.0

    def __init__(self, response: str | list[str]):
        self.responses = [response] if isinstance(response, str) else list(response)
        self.calls = []

    def generate(self, system_prompt: str, user_prompt: str) -> str:
        self.calls.append((system_prompt, user_prompt))
        if not self.responses:
            raise AssertionError("FakeSummaryClient received an unexpected extra call")
        return self.responses.pop(0)


class ExaNewsInspectionScriptTests(unittest.TestCase):
    @staticmethod
    def _payload() -> dict:
        return {
            "ticker": "SUZLON.NS",
            "lookback_days": 30,
            "inspected_at": NOW.isoformat(),
            "company": {
                "canonical_name": "Suzlon Energy Ltd.",
                "market": "INDIA",
                "provenance": "NSE:NIFTY500",
            },
            "fetch_status": {
                "status": "loaded",
                "remote_call_count": 2,
            },
            "queries_executed_this_run": [
                {
                    "query_class": "orders_deals",
                    "returned_count": 10,
                    "accepted_count": 1,
                    "new_count": 1,
                    "cost_usd": 0.007,
                    "cache_hit": False,
                    "discard_reasons": {"entity_mismatch": 9},
                }
            ],
            "budget": {"cost_usd": 0.007, "budget_usd": 0.05},
            "articles": [
                {
                    "published_at": NOW.isoformat(),
                    "first_seen_at": NOW.isoformat(),
                    "source": "exa",
                    "domain": "example.com",
                    "title": "Suzlon wins a wind-energy order",
                    "canonical_url": "https://example.com/suzlon-order",
                    "body_excerpt": "Suzlon reported a new wind-energy order.",
                    "matched_alias": "suzlon energy",
                    "first_query_class": "orders_deals",
                    "credibility": 0.7,
                    "salience": 1.0,
                    "is_english": True,
                    "is_substantive": True,
                    "contains_financial_keywords": True,
                    "entity_distinctiveness": "high",
                }
            ],
        }

    def test_defaults_to_suzlon_and_separate_inspection_database(self):
        args = build_parser().parse_args([])

        self.assertEqual(args.ticker, "SUZLON.NS")
        self.assertEqual(args.db.name, "news_inspection.sqlite")
        self.assertEqual(args.daily_budget_usd, 0.05)

    def test_unsuffixed_symbol_is_treated_as_nse(self):
        args = build_parser().parse_args(["suzlon", "--fetch-only"])

        self.assertEqual(args.ticker, "SUZLON.NS")
        self.assertTrue(args.fetch_only)

    def test_article_payload_is_bounded_and_keeps_audit_fields(self):
        article = NewsArticle(
            url_hash="hash",
            canonical_url="https://example.com/suzlon",
            domain="example.com",
            title="Suzlon wins an order",
            body="abcdefghij",
            highlights=(),
            published_at=NOW,
            first_seen_at=NOW,
            last_seen_at=NOW,
            provider_name="exa",
            provider_id="provider-id",
            ticker="SUZLON.NS",
            matched_alias="suzlon energy",
            first_query_class="orders_deals",
            credibility=0.7,
            salience=1.0,
            is_english=True,
            is_substantive=True,
            contains_financial_keywords=True,
            entity_distinctiveness="high",
        )

        payload = _article_payload(article, body_chars=5)

        self.assertEqual(payload["body_excerpt"], "abcde")
        self.assertEqual(payload["matched_alias"], "suzlon energy")
        self.assertEqual(payload["first_query_class"], "orders_deals")

    def test_fetch_log_output_omits_request_identifiers_and_headers(self):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "inspection.sqlite"
            store = NewsStore(db)
            store.record_fetch(
                attempted_at=NOW,
                ticker="SUZLON.NS",
                query_class="core",
                query_version="test-v1",
                window_start=NOW - timedelta(days=7),
                window_end=NOW,
                request_id="provider-request-id",
                returned_count=10,
                accepted_count=7,
                new_count=6,
                discard_reasons={"entity_mismatch": 3},
                cost_usd=0.007,
                status="success",
            )

            rows = _fetch_log_entries(
                db,
                ticker="SUZLON.NS",
                started_at=NOW - timedelta(seconds=1),
            )

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["accepted_count"], 7)
        self.assertEqual(rows[0]["discard_reasons"], {"entity_mismatch": 3})
        self.assertNotIn("request_id", rows[0])
        self.assertNotIn("headers", rows[0])

    def test_llm_summary_requires_valid_source_citations(self):
        client = FakeSummaryClient(
            "### Executive summary\n\n- Suzlon reported a new order. [1]"
        )
        with patch(
            "investment_research.analysis.narration.combiner_client."
            "build_default_ollama_client",
            return_value=client,
        ):
            result = _generate_news_summary(
                self._payload(),
                model=None,
                timeout_seconds=45,
                max_tokens=800,
            )

        self.assertEqual(result["source"], "ollama")
        self.assertEqual(result["model"], "summary-model")
        self.assertEqual(client.timeout_seconds, 45)
        self.assertEqual(client.max_tokens, 800)
        self.assertIn("untrusted quoted data", client.calls[0][0])
        self.assertEqual(len(client.calls), 1)

    def test_uncited_llm_summary_gets_one_validated_repair_attempt(self):
        client = FakeSummaryClient(
            [
                "### Executive summary\n\n- Suzlon reported a new order.",
                "### Executive summary\n\n- Suzlon reported a new order. [1]",
            ]
        )
        with patch(
            "investment_research.analysis.narration.combiner_client."
            "build_default_ollama_client",
            return_value=client,
        ):
            result = _generate_news_summary(
                self._payload(),
                model=None,
                timeout_seconds=45,
                max_tokens=800,
            )

        self.assertEqual(result["source"], "ollama_repaired")
        self.assertIn("did not cite", result["repair_reason"])
        self.assertEqual(len(client.calls), 2)
        self.assertIn("Preserve the draft's meaning", client.calls[1][0])
        self.assertIn("FIRST DRAFT", client.calls[1][1])
        self.assertIn("SOURCE PAYLOAD", client.calls[1][1])

    def test_out_of_range_llm_citation_uses_deterministic_fallback(self):
        client = FakeSummaryClient(
            [
                "### Executive summary\n\n- Unsupported development. [2]",
                "### Executive summary\n\n- Unsupported development. [3]",
            ]
        )
        with patch(
            "investment_research.analysis.narration.combiner_client."
            "build_default_ollama_client",
            return_value=client,
        ):
            result = _generate_news_summary(
                self._payload(),
                model=None,
                timeout_seconds=45,
                max_tokens=800,
            )

        self.assertEqual(result["source"], "deterministic_fallback")
        self.assertIn("citation repair failed", result["reason"])
        self.assertIn("Suzlon wins a wind-energy order", result["markdown"])
        self.assertEqual(len(client.calls), 2)

    def test_markdown_report_is_written_with_summary_and_source_appendix(self):
        client = FakeSummaryClient(
            "### Executive summary\n\n- Suzlon reported a new order. [1]"
        )
        with TemporaryDirectory() as directory:
            output = Path(directory) / "suzlon-news.md"
            args = build_parser().parse_args(
                [
                    "SUZLON.NS",
                    "--fetch-only",
                    "--summary-output",
                    str(output),
                ]
            )
            with patch(
                "investment_research.analysis.narration.combiner_client."
                "build_default_ollama_client",
                return_value=client,
            ):
                result = _write_markdown_summary(args, self._payload())
            markdown = output.read_text(encoding="utf-8")

        self.assertEqual(result["source"], "ollama")
        self.assertIn("# EXA News Inspection Report", markdown)
        self.assertIn("## News Summary", markdown)
        self.assertIn("## Query Diagnostics", markdown)
        self.assertIn("## Source Appendix", markdown)
        self.assertIn("[Open article]", markdown)
        self.assertNotIn("API_KEY", markdown)


if __name__ == "__main__":
    unittest.main()
