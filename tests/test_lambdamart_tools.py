import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from investment_research.research.datasets import builder as datasetBuilder
# The regime downloads are resolved inside the acquisition module that owns
# them, so that is where they must be patched; patching the dataset builder's
# re-export would bind nothing and the test would hit the network.
from investment_research.data.acquisition.us import regime_features as regime_features_module
from investment_research.research.diagnostics.check_india_nsetools_history_coverage import (
    _detect_history_methods,
    _nsetools_symbol_from_ticker,
    _probe_bhavcopy_history,
    _probe_dates,
    _stock_code_set_from_payload,
)
from investment_research.research.diagnostics.check_india_fmp_coverage import (
    _build_summary as _build_fmp_summary,
    _fmp_date_bounds,
    _fmp_report_count,
    _fmp_symbol_candidates,
    _recommend as _recommend_fmp,
    _score_fmp_symbol_match,
)
from investment_research.research.datasets.india_bhavcopy_stores import BhavcopyPriceStore, CorporateActionStore
from investment_research.data.acquisition.india.nse_archive import (
    bhavcopy_filename,
    bhavcopy_urls,
    index_close_urls,
    sec_bhavdata_urls,
)
from investment_research.data.ingestion.bhavcopy.download import (
    build_benchmark_levels_from_index_close,
    build_current_membership_from_constituents,
)
from investment_research.research.datasets.prepare_india_bhavcopy_stores import run as run_bhavcopy_store_prep
from investment_research.research.datasets.builder import (
    AlphaVantageClient,
    SECFundamentalLoader,
    US_SECTOR_ETFS,
    US_TICKERS,
    build_india_bhavcopy_dataset,
    _stream_enriched_checkpoints_to_parquet,
    _write_checkpoint,
    add_label_variants,
    add_regime_features,
    add_sector_relative_features,
    canonicalize_india_sector,
    load_india_universe_metadata,
    resolve_market_sector,
)
from investment_research.data.reference.sector_fallbacks import (
    canonicalize_us_sector,
    get_us_sector_fallback,
    resolve_us_sector,
)
from investment_research.data.reference.ticker_maintenance import normalize_us_ticker_universe
from investment_research.research.models.eda_lambdamart_dataset import (
    build_recommendations,
    drift_table,
    feature_quality_table,
    summarize_frame,
)
from investment_research.research.models.lambdamart_common import (
    infer_feature_columns,
    make_query_relevance_labels,
)
from investment_research.research.models.lambdamart_metrics import evaluate_ranking_frame, ndcg_at_k
from investment_research.research.models.compare_lambdamart_final_models import (
    build_ensemble_predictions,
    prediction_overlap,
    rank_normalize_by_query,
    select_ensemble_method,
    sector_exposure,
    zscore_by_query,
)
from investment_research.research.models.train_lambdamart_final import (
    DEFAULT_FIXED_ROUNDS,
    DEFAULT_MODEL_VERSION,
    DEFAULT_OUTPUT_DIR,
    build_arg_parser as build_final_arg_parser,
    train_final_model,
)
from investment_research.research.models.test_lambdamart_final_model import (
    _top_bottom_summary,
    _validate_features,
)
from investment_research.research.models.validate_lambdamart_dataset import _sanitize_training_rows


class LambdaMartToolsTests(unittest.TestCase):
    def test_ndcg_rewards_better_ranking(self):
        labels = [0.2, 0.1, -0.1]
        good_scores = [0.9, 0.5, 0.1]
        bad_scores = [0.1, 0.5, 0.9]
        self.assertGreater(ndcg_at_k(labels, good_scores, 3), ndcg_at_k(labels, bad_scores, 3))

    def test_query_relevance_labels_match_training_bins(self):
        labels = [0.10, -0.20, 0.30, 0.05]
        self.assertEqual(
            make_query_relevance_labels(labels, relevance_bins=5).tolist(),
            [3.0, 1.0, 4.0, 2.0],
        )

    def test_evaluate_ranking_frame_returns_expected_keys(self):
        frame = pd.DataFrame(
            {
                "query_id": ["A", "A", "A", "B", "B"],
                "label_12m_excess": [0.2, 0.1, -0.1, 0.3, -0.2],
                "label_outperform": [1, 1, 0, 1, 0],
                "prediction": [0.9, 0.7, 0.1, 0.8, 0.2],
            }
        )
        metrics = evaluate_ranking_frame(frame)
        self.assertEqual(metrics["query_count"], 2)
        self.assertIn("ndcg@5", metrics)
        self.assertIn("precision@3", metrics)
        self.assertIn("long_short_spread@1", metrics)
        self.assertGreaterEqual(metrics["ndcg@5"], 0.0)

    def test_lambdamart_validator_sanitizes_training_rows(self):
        frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(
                    ["2024-03-31", "2024-03-31", "2024-03-31", "2024-06-30", "2024-09-30"]
                ),
                "ticker": ["AAA", "BBB", "AAA", "CCC", "DDD"],
                "market": ["IN", "IN", "IN", "IN", "IN"],
                "sector": ["Banks", "FMCG", "Banks", "Energy", "None"],
                "query_id": ["20240331", "20240331", "20240331", "20240630", "20240930"],
                "feature_with_nan": [1.0, None, 1.0, 2.0, 3.0],
                "label_12m_excess": [0.1, -0.1, 0.2, 0.3, 0.4],
            }
        )
        args = SimpleNamespace(
            query_col="query_id",
            label_col="label_12m_excess",
            date_col="rebalance_date",
            min_query_size=2,
        )

        cleaned, summary = _sanitize_training_rows(frame, args)

        self.assertEqual(["AAA", "BBB"], cleaned["ticker"].tolist())
        self.assertEqual(2, summary["training_rows_after_cleaning"])
        self.assertEqual(1, summary["dropped_missing_critical"])
        self.assertEqual(1, summary["dropped_duplicate_query_ticker"])
        self.assertEqual(1, summary["dropped_small_query_groups"])
        self.assertTrue(cleaned["feature_with_nan"].isna().any())

    def test_eda_helpers_flag_constant_and_missing_features(self):
        frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2024-01-31", "2024-01-31", "2024-02-29", "2024-02-29"]),
                "ticker": ["AAA", "BBB", "AAA", "BBB"],
                "market": ["US", "US", "US", "US"],
                "sector": ["Tech", "Tech", "Tech", "Tech"],
                "query_id": ["20240131", "20240131", "20240229", "20240229"],
                "feature_good": [1.0, 2.0, 1.5, 2.5],
                "feature_constant": [1.0, 1.0, 1.0, 1.0],
                "feature_missing": [None, None, None, 1.0],
                "label_12m_excess": [0.1, -0.1, 0.2, -0.2],
                "label_outperform": [1, 0, 1, 0],
            }
        )
        feature_cols = infer_feature_columns(frame)
        summary = summarize_frame(frame, "train", feature_cols)
        quality = feature_quality_table(frame, feature_cols)
        drift = drift_table(frame, {"val": frame.copy()}, feature_cols)
        recommendations = build_recommendations(quality, drift)

        self.assertIn("feature_constant", quality["feature"].tolist())
        self.assertTrue(summary["constant_features"])
        self.assertTrue(any("feature_constant" in rec for rec in recommendations))

    def test_us_sector_fallback_covers_builder_universe(self):
        missing = [
            ticker for ticker in US_TICKERS
            if get_us_sector_fallback(ticker) == "Unknown"
        ]
        self.assertEqual([], missing)

        fallback_sectors = {get_us_sector_fallback(ticker) for ticker in US_TICKERS}
        self.assertTrue(fallback_sectors.issubset(US_SECTOR_ETFS))

    def test_sector_resolver_prefers_live_metadata(self):
        self.assertEqual("Technology", resolve_us_sector("AAPL", None))
        self.assertEqual("Utilities", resolve_us_sector("AAPL", "Utilities"))

    def test_us_sector_canonicalization_maps_yfinance_aliases(self):
        self.assertEqual("Financials", canonicalize_us_sector("Financial Services"))
        self.assertEqual("Health Care", canonicalize_us_sector("Healthcare"))
        self.assertEqual("Consumer Discretionary", canonicalize_us_sector("Consumer Cyclical"))
        self.assertEqual("Consumer Staples", canonicalize_us_sector("Consumer Defensive"))
        self.assertEqual("Materials", canonicalize_us_sector("Basic Materials"))
        self.assertEqual("Financials", resolve_us_sector("AAPL", "Financial Services"))

    def test_india_sector_canonicalization_maps_provider_aliases(self):
        self.assertEqual("Information Technology", canonicalize_india_sector("Technology"))
        self.assertEqual("Banks", canonicalize_india_sector("Financial Services"))
        self.assertEqual("Pharmaceuticals", canonicalize_india_sector("Healthcare"))
        self.assertEqual("FMCG", canonicalize_india_sector("Consumer Defensive"))
        self.assertEqual("Metals", canonicalize_india_sector("Basic Materials"))
        self.assertEqual("Unknown", canonicalize_india_sector(""))
        self.assertEqual("Banks", resolve_market_sector("IN", "HDFCBANK.NS", "Financial Services"))

    def test_alpha_vantage_symbol_resolution_and_report_cutoff(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            client = AlphaVantageClient(
                api_key="demo",
                cache_dir=tmpdir,
                symbol_map={"TCS.NS": "TCS.BSE"},
                auto_resolve_symbols=False,
            )

            self.assertEqual(client.resolve_symbol("TCS.NS"), "TCS.BSE")
            self.assertEqual(client.resolve_symbol("INFY.NS"), "INFY.BSE")
            self.assertEqual(client.resolve_symbol("^NSEI"), "NIFTY50.INDX")

        payload = {
            "annualReports": [
                {"fiscalDateEnding": "2025-03-31", "totalRevenue": "300"},
                {"fiscalDateEnding": "2024-03-31", "totalRevenue": "200"},
                {"fiscalDateEnding": "bad", "totalRevenue": "100"},
            ]
        }
        selected = SECFundamentalLoader._alpha_reports(payload, pd.Timestamp("2024-12-31"))

        self.assertEqual([report["fiscalDateEnding"] for report in selected], ["2024-03-31"])
        self.assertEqual(SECFundamentalLoader._alpha_num({"PERatio": "21.5"}, "PERatio"), 21.5)

    def test_alpha_vantage_symbol_discovery_prefers_india_inr_match_and_caches(self):
        payload = {
            "bestMatches": [
                {
                    "1. symbol": "INFY",
                    "2. name": "Infosys Limited ADR",
                    "3. type": "Equity",
                    "4. region": "United States",
                    "8. currency": "USD",
                },
                {
                    "1. symbol": "INFY.BSE",
                    "2. name": "Infosys Limited",
                    "3. type": "Equity",
                    "4. region": "India/Bombay",
                    "8. currency": "INR",
                },
            ]
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            client = AlphaVantageClient(api_key="demo", cache_dir=tmpdir)
            with patch.object(client, "_fetch_symbol_search", return_value=payload):
                self.assertEqual(client.discover_symbol("INFY.NS"), "INFY.BSE")

            cached_client = AlphaVantageClient(api_key="demo", cache_dir=tmpdir)
            with patch.object(cached_client, "_fetch_symbol_search") as search:
                self.assertEqual(cached_client.resolve_symbol("INFY.NS"), "INFY.BSE")
                search.assert_not_called()

    def test_alpha_vantage_symbol_discovery_uses_company_name_fallback(self):
        empty_payload = {"bestMatches": []}
        company_payload = {
            "bestMatches": [
                {
                    "1. symbol": "AIAENG.BSE",
                    "2. name": "AIA Engineering Limited",
                    "3. type": "Equity",
                    "4. region": "India/Bombay",
                    "8. currency": "INR",
                }
            ]
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            client = AlphaVantageClient(api_key="demo", cache_dir=tmpdir)

            def fake_search(term):
                return company_payload if term == "AIA Engineering Ltd." else empty_payload

            with patch.object(client, "_fetch_symbol_search", side_effect=fake_search):
                self.assertEqual(
                    client.discover_symbol(
                        "AIAENG.NS",
                        metadata={"company_name": "AIA Engineering Ltd."},
                    ),
                    "AIAENG.BSE",
                )

    def test_alpha_vantage_service_message_is_detected(self):
        self.assertEqual(
            AlphaVantageClient._alpha_vantage_message({"Note": "rate limit"}),
            "rate limit",
        )
        self.assertEqual(
            AlphaVantageClient._alpha_vantage_message({"Information": "invalid or unavailable"}),
            "invalid or unavailable",
        )
        self.assertIsNone(AlphaVantageClient._alpha_vantage_message({"bestMatches": []}))

    def test_fmp_symbol_candidates_and_scoring_prefer_india_matches(self):
        metadata = {
            "nse_symbol": "INFY",
            "company_name": "Infosys Limited",
        }
        candidates = _fmp_symbol_candidates("INFY.NS", metadata)

        self.assertEqual(candidates[:3], ["INFY.NS", "INFY.BO", "INFY.NSE"])
        india_score = _score_fmp_symbol_match(
            "INFY.NS",
            {
                "symbol": "INFY.NS",
                "name": "Infosys Limited",
                "exchangeShortName": "NSE",
                "currency": "INR",
                "type": "stock",
            },
            metadata,
        )
        adr_score = _score_fmp_symbol_match(
            "INFY.NS",
            {
                "symbol": "INFY",
                "name": "Infosys Limited ADR",
                "exchangeShortName": "NYSE",
                "currency": "USD",
                "type": "stock",
            },
            metadata,
        )

        self.assertGreater(india_score, adr_score)

    def test_fmp_report_helpers_and_summary_verdict(self):
        reports = [
            {"date": "2024-03-31", "fillingDate": "2024-05-20"},
            {"date": "2023-03-31", "fillingDate": "2023-05-21"},
            {"date": "bad", "fillingDate": ""},
        ]
        first_date, last_date, rows = _fmp_date_bounds(reports, "date")

        self.assertEqual(_fmp_report_count(reports), 3)
        self.assertEqual((first_date, last_date, rows), ("2023-03-31", "2024-03-31", 2))
        self.assertEqual(
            _recommend_fmp({"fmp_has_prices": True, "fmp_has_fundamentals": True}),
            "fmp_full_fallback_candidate",
        )

        frame = pd.DataFrame(
            {
                "ticker": ["A.NS", "B.NS", "C.NS"],
                "fmp_symbol_found": [True, True, False],
                "fmp_profile_ok": [True, True, False],
                "fmp_has_prices": [True, True, False],
                "fmp_has_fundamentals": [True, False, False],
                "fmp_has_filing_dates": [True, False, False],
                "fmp_message": ["", "plan does not include exchange", "plan does not include exchange"],
                "fmp_error": ["", "", "timeout"],
                "recommendation": [
                    "fmp_full_fallback_candidate",
                    "fmp_live_price_candidate",
                    "missing_or_unusable",
                ],
            }
        )
        summary = _build_fmp_summary(frame, start="2024-01-01", end="2024-12-31")

        self.assertEqual(summary["fmp_has_prices_and_fundamentals"], 1)
        self.assertEqual(summary["coverage_pct"]["full_price_and_fundamental"], 33.3)
        self.assertEqual(summary["verdict"], "insufficient_coverage_in_sample")
        self.assertEqual(summary["top_fmp_messages"], {"plan does not include exchange": 2})
        self.assertEqual(summary["top_fmp_errors"], {"timeout": 1})

    def test_india_universe_loader_reads_nse_constituent_metadata(self):
        csv_text = (
            "Company Name,Industry,Symbol,Series,ISIN Code\n"
            "Reliance Industries,Oil Gas & Consumable Fuels,RELIANCE,EQ,INE002A01018\n"
            "Tata Consultancy Services,Information Technology,TCS,EQ,INE467B01029\n"
            "HDFC Bank,Financial Services,HDFCBANK,EQ,INE040A01034\n"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "nifty500.csv"
            csv_path.write_text(csv_text)
            tickers, metadata = load_india_universe_metadata(
                universe_csv=str(csv_path),
                target_size=2,
                index_name="NIFTY 500",
            )

        self.assertEqual(tickers, ["RELIANCE.NS", "TCS.NS"])
        self.assertEqual(metadata["RELIANCE.NS"]["sector"], "Energy")
        self.assertEqual(metadata["TCS.NS"]["sector"], "Information Technology")
        self.assertEqual(metadata["TCS.NS"]["index_membership"], "NIFTY 500")
        self.assertEqual(metadata["TCS.NS"]["currency"], "INR")

    def test_nsetools_checker_normalizes_project_tickers(self):
        self.assertEqual("RELIANCE", _nsetools_symbol_from_ticker("RELIANCE.NS"))
        self.assertEqual("TCS", _nsetools_symbol_from_ticker("TCS", {"nse_symbol": "tcs"}))
        self.assertEqual("INFY", _nsetools_symbol_from_ticker("INFY.BSE"))

    def test_nsetools_checker_normalizes_stock_code_payload(self):
        payload = {
            "SYMBOL": "NAME OF COMPANY",
            "RELIANCE": "Reliance Industries",
            "TCS": "Tata Consultancy Services",
        }
        self.assertEqual({"RELIANCE", "TCS"}, _stock_code_set_from_payload(payload))

    def test_nsetools_checker_detects_history_like_methods(self):
        class FakeNse:
            def get_quote(self, symbol):
                return {"symbol": symbol}

            def get_history(self, symbol, start, end):
                return []

        methods = _detect_history_methods(FakeNse())
        self.assertEqual(["get_history"], [item["name"] for item in methods])

    def test_nsetools_checker_builds_endpoint_probe_dates(self):
        probes = _probe_dates(date(2006, 6, 25), date(2026, 6, 25), "endpoints")
        self.assertEqual([date(2006, 6, 25), date(2026, 6, 25)], probes)

    def test_nsetools_bhavcopy_probe_counts_symbol_coverage(self):
        old_frame = pd.DataFrame(
            {
                "SYMBOL": ["RELIANCE", "TCS"],
                "SERIES": ["EQ", "EQ"],
                "OPEN": [1.0, 2.0],
                "HIGH": [1.1, 2.1],
                "LOW": [0.9, 1.9],
                "CLOSE": [1.0, 2.0],
                "TOTTRDQTY": [100, 200],
                "TIMESTAMP": ["26-JUN-2006", "26-JUN-2006"],
            }
        )
        new_frame = pd.concat(
            [
                old_frame,
                pd.DataFrame(
                    {
                        "SYMBOL": ["NEWIPO"],
                        "SERIES": ["EQ"],
                        "OPEN": [3.0],
                        "HIGH": [3.1],
                        "LOW": [2.9],
                        "CLOSE": [3.0],
                        "TOTTRDQTY": [300],
                        "TIMESTAMP": ["25-JUN-2026"],
                    }
                ),
            ],
            ignore_index=True,
        )

        def fake_download(target, timeout, verify_tls):
            if target == date(2006, 6, 26):
                return old_frame, "old-url", ""
            if target == date(2026, 6, 25):
                return new_frame, "new-url", ""
            return None, "", "missing"

        with patch(
            "investment_research.research.diagnostics.check_india_nsetools_history_coverage._download_bhavcopy_frame",
            side_effect=fake_download,
        ):
            rows, summary = _probe_bhavcopy_history(
                symbols={"RELIANCE", "TCS", "NEWIPO"},
                start=date(2006, 6, 26),
                end=date(2026, 6, 25),
                frequency="endpoints",
                lookback_days=0,
                timeout=1.0,
                verify_tls=True,
                max_probe_dates=0,
            )

        self.assertEqual(2, len(rows))
        self.assertEqual(2, summary["probe_dates_available"])
        self.assertEqual(2, summary["first_available_symbol_matches"])
        self.assertEqual(3, summary["symbols_seen_any_probe"])
        self.assertTrue(summary["all_probe_dates_have_required_columns"])

    def test_yfinance_loader_uses_metadata_when_info_fails(self):
        dates = pd.to_datetime(["2024-03-31", "2023-03-31", "2022-03-31"])
        fin = pd.DataFrame(
            {
                dates[0]: {
                    "Total Revenue": 300.0,
                    "Net Income": 30.0,
                    "Operating Income": 45.0,
                    "Gross Profit": 120.0,
                },
                dates[1]: {"Total Revenue": 240.0, "Net Income": 24.0},
                dates[2]: {"Total Revenue": 200.0, "Net Income": 20.0},
            }
        )
        bs = pd.DataFrame(
            {
                dates[0]: {
                    "Total Assets": 500.0,
                    "Total Debt": 100.0,
                    "Stockholders Equity": 250.0,
                    "Cash And Cash Equivalents": 40.0,
                    "Current Assets": 180.0,
                    "Current Liabilities": 90.0,
                }
            }
        )
        cf = pd.DataFrame(
            {
                dates[0]: {"Operating Cash Flow": 50.0, "Capital Expenditure": -15.0},
                dates[1]: {"Operating Cash Flow": 45.0, "Capital Expenditure": -12.0},
                dates[2]: {"Operating Cash Flow": 35.0, "Capital Expenditure": -10.0},
            }
        )

        class FakeStock:
            fast_info = {"market_cap": 1000.0, "currency": "INR"}
            financials = fin
            balance_sheet = bs
            cashflow = cf
            quarterly_financials = pd.DataFrame()
            quarterly_balance_sheet = pd.DataFrame()
            quarterly_cashflow = pd.DataFrame()

            @property
            def info(self):
                raise TypeError("argument of type 'NoneType' is not iterable")

        loader = SECFundamentalLoader(
            market="IN",
            provider="yfinance",
            ticker_metadata={
                "RELIANCE.NS": {
                    "sector": "Energy",
                    "industry": "Oil Gas & Consumable Fuels",
                    "company_name": "Reliance Industries",
                }
            },
        )
        with patch.object(datasetBuilder.yf, "Ticker", return_value=FakeStock()):
            fund = loader.get_filing_fundamentals("RELIANCE.NS", pd.Timestamp("2024-12-31"))

        self.assertIsNotNone(fund)
        self.assertEqual(fund["sector"], "Energy")
        self.assertEqual(fund["market_cap"], 1000.0)
        self.assertGreater(fund["roe"], 0)

    def test_india_bhavcopy_builder_uses_pit_membership_and_fixed_benchmark(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            dates = pd.bdate_range("2020-01-01", "2022-06-30")
            tickers = [f"T{i}.NS" for i in range(6)]
            price_rows = []
            for ticker_idx, ticker in enumerate(tickers):
                symbol = ticker.replace(".NS", "")
                for day_idx, day in enumerate(dates):
                    close = 100.0 + ticker_idx * 5.0 + day_idx * (0.08 + ticker_idx * 0.002)
                    price_rows.append(
                        {
                            "date": day.date().isoformat(),
                            "symbol": symbol,
                            "isin": f"INE{ticker_idx:09d}",
                            "close": close,
                            "adj_close": close,
                            "volume": 1000 + ticker_idx * 10 + day_idx,
                            "delivery_pct": 45.0 + ticker_idx,
                        }
                    )
            price_path = tmp_path / "prices.csv"
            pd.DataFrame(price_rows).to_csv(price_path, index=False)

            membership_path = tmp_path / "membership.csv"
            pd.DataFrame(
                [
                    {
                        "ticker": ticker,
                        "isin": f"INE{idx:09d}",
                        "company_name": f"Test {idx}",
                        "sector": "Financial Services",
                        "industry": "Banks",
                        "index_name": "NIFTY 500",
                        "effective_from": "2019-01-01",
                        "effective_to": "",
                    }
                    for idx, ticker in enumerate(tickers)
                ]
            ).to_csv(membership_path, index=False)

            benchmark_path = tmp_path / "benchmark.csv"
            pd.DataFrame(
                {
                    "date": [day.date().isoformat() for day in dates],
                    "benchmark": ["nifty500"] * len(dates),
                    "level": [10000.0 + idx * 4.0 for idx in range(len(dates))],
                }
            ).to_csv(benchmark_path, index=False)

            output_path = tmp_path / "lambdamart_raw_IN.parquet"
            built = build_india_bhavcopy_dataset(
                tickers=tickers,
                start="2020-03-31",
                end="2021-03-31",
                output_path=str(output_path),
                price_store_path=str(price_path),
                membership_history_path=str(membership_path),
                benchmark_store_path=str(benchmark_path),
                benchmark_name="nifty500",
                rebalance_mode="quarter_end",
            )

            output_exists = output_path.exists()
            report_path = Path(str(output_path).replace(".parquet", "_report.json"))
            report_payload = json.loads(report_path.read_text())

        self.assertFalse(built.empty)
        self.assertTrue(output_exists)
        self.assertEqual(set(built["benchmark_name"]), {"nifty500"})
        self.assertTrue(built["label_12m_excess"].notna().all())
        self.assertTrue(built["as_of_date"].notna().all())
        self.assertIn("price_momentum_3m", built.columns)
        self.assertIn("membership_effective_from", built.columns)
        self.assertTrue((built["sector"] == "Banks").all())
        self.assertIn("gate_results", report_payload)
        self.assertTrue(report_payload["gate_results"]["pit_membership_hard_filter_applied"]["passed"])

    def test_bhavcopy_price_store_applies_corporate_action_factor_when_no_adj_close(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            price_path = tmp_path / "prices.csv"
            pd.DataFrame(
                {
                    "date": ["2020-01-01", "2020-01-02"],
                    "symbol": ["AAA", "AAA"],
                    "isin": ["INE000000001", "INE000000001"],
                    "close": [100.0, 110.0],
                }
            ).to_csv(price_path, index=False)

            actions_path = tmp_path / "actions.csv"
            pd.DataFrame(
                {
                    "date": ["2019-12-31"],
                    "ticker": ["AAA.NS"],
                    "isin": ["INE000000001"],
                    "adjustment_factor": [0.5],
                }
            ).to_csv(actions_path, index=False)

            store = BhavcopyPriceStore(
                price_path,
                corporate_actions=CorporateActionStore(actions_path),
            )

        series = store.price_series("AAA.NS")
        self.assertEqual(series.tolist(), [50.0, 55.0])
        snapshot = store.feature_snapshot("AAA.NS", pd.Timestamp("2020-01-02"))
        self.assertEqual(snapshot.adjustment_status, "adjusted_close_from_corporate_action_factor")

    def test_prepare_india_bhavcopy_stores_normalizes_local_raw_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            raw_dir = tmp_path / "raw"
            raw_dir.mkdir()
            pd.DataFrame(
                {
                    "SYMBOL": ["AAA", "BBB", "PREF"],
                    "SERIES": ["EQ", "EQ", "BE"],
                    "OPEN": [10.0, 20.0, 5.0],
                    "HIGH": [11.0, 21.0, 6.0],
                    "LOW": [9.0, 19.0, 4.0],
                    "CLOSE": [10.5, 20.5, 5.5],
                    "TOTTRDQTY": [1000, 2000, 100],
                    "TIMESTAMP": ["01-JAN-2020", "01-JAN-2020", "01-JAN-2020"],
                }
            ).to_csv(raw_dir / "cm01JAN2020bhav.csv", index=False)
            pd.DataFrame(
                {
                    "SYMBOL": ["AAA", "BBB"],
                    "SERIES": ["EQ", "EQ"],
                    "OPEN_PRICE": [10.0, 20.0],
                    "HIGH_PRICE": [11.0, 21.0],
                    "LOW_PRICE": [9.0, 19.0],
                    "CLOSE_PRICE": [10.5, 20.5],
                    "TTL_TRD_QNTY": [1000, 2000],
                    "DELIV_QTY": [700, 1500],
                    "DELIV_PER": [70.0, 75.0],
                    "DATE1": ["01-Jan-2020", "01-Jan-2020"],
                }
            ).to_csv(raw_dir / "sec_bhavdata_full_01012020.csv", index=False)

            membership_input = tmp_path / "membership.csv"
            pd.DataFrame(
                {
                    "ticker": ["AAA.NS"],
                    "effective_from": ["2019-01-01"],
                    "index_name": ["NIFTY 500"],
                }
            ).to_csv(membership_input, index=False)
            benchmark_input = tmp_path / "benchmark.csv"
            pd.DataFrame({"date": ["2020-01-01"], "benchmark": ["nifty500"], "level": [100.0]}).to_csv(
                benchmark_input,
                index=False,
            )
            output_dir = tmp_path / "stores"
            manifest = run_bhavcopy_store_prep(
                SimpleNamespace(
                    output_dir=str(output_dir),
                    raw_bhavcopy_dir=str(raw_dir),
                    membership_input=str(membership_input),
                    benchmark_input=str(benchmark_input),
                    corporate_actions_input=None,
                )
            )
            prices = pd.read_parquet(output_dir / "bhavcopy_prices.parquet")
            membership_exists = (output_dir / "pit_membership.parquet").exists()
            benchmark_exists = (output_dir / "benchmark_levels.parquet").exists()

        self.assertEqual(manifest["stores"]["price"]["rows"], 2)
        self.assertEqual(sorted(prices["symbol"].tolist()), ["AAA", "BBB"])
        self.assertEqual(prices["delivery_qty"].dropna().astype(int).tolist(), [700, 1500])
        self.assertTrue(membership_exists)
        self.assertTrue(benchmark_exists)

    def test_nse_downloader_builds_archive_urls_and_derived_inputs(self):
        target = date(2024, 6, 27)
        self.assertEqual(bhavcopy_filename(target), "cm27JUN2024bhav.csv.zip")
        self.assertIn(
            "https://archives.nseindia.com/content/historical/EQUITIES/2024/JUN/cm27JUN2024bhav.csv.zip",
            bhavcopy_urls(target),
        )
        self.assertIn(
            "https://archives.nseindia.com/products/content/sec_bhavdata_full_27062024.csv",
            sec_bhavdata_urls(target),
        )
        self.assertIn(
            "https://archives.nseindia.com/content/indices/ind_close_all_27062024.csv",
            index_close_urls(target),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            index_dir = tmp_path / "raw_index_close"
            index_dir.mkdir()
            pd.DataFrame(
                {
                    "Index Name": ["Nifty 50", "Nifty 500"],
                    "Index Date": ["27-Jun-2024", "27-Jun-2024"],
                    "Closing Index Value": [24000.0, 22000.0],
                }
            ).to_csv(index_dir / "ind_close_all_27062024.csv", index=False)
            benchmark_summary = build_benchmark_levels_from_index_close(
                index_dir,
                tmp_path / "benchmark_levels.csv",
                benchmark="nifty500",
                index_name="NIFTY 500",
            )
            benchmark_rows = pd.read_csv(tmp_path / "benchmark_levels.csv")

            constituents = tmp_path / "ind_nifty500list.csv"
            pd.DataFrame(
                {
                    "Company Name": ["Alpha Ltd"],
                    "Industry": ["Financial Services"],
                    "Symbol": ["ALPHA"],
                    "ISIN Code": ["INE000000001"],
                }
            ).to_csv(constituents, index=False)
            membership_summary = build_current_membership_from_constituents(
                constituents,
                tmp_path / "membership.csv",
                effective_from=date(2020, 1, 1),
            )
            membership_rows = pd.read_csv(tmp_path / "membership.csv")

        self.assertEqual(benchmark_summary["rows"], 1)
        self.assertEqual(benchmark_rows.to_dict("records")[0]["level"], 22000.0)
        self.assertEqual(membership_summary["rows"], 1)
        self.assertEqual(membership_rows.to_dict("records")[0]["ticker"], "ALPHA.NS")
        self.assertIn("Current-constituent bootstrap", membership_summary["warning"])

    def test_us_ticker_normalization_applies_aliases_and_removals(self):
        update = normalize_us_ticker_universe(["FI", "MMC", "ANSS", "AAPL", "FISV"])
        self.assertEqual(["FISV", "MRSH", "AAPL"], update.normalized_tickers)
        self.assertEqual({"FI": "FISV", "MMC": "MRSH"}, update.aliases_applied)
        self.assertIn("ANSS", update.retired_removed)

    def test_final_trainer_defaults_match_selected_production_plan(self):
        args = build_final_arg_parser().parse_args([])

        self.assertEqual(args.output_dir, DEFAULT_OUTPUT_DIR)
        self.assertEqual(args.model_version, DEFAULT_MODEL_VERSION)
        self.assertEqual(args.num_boost_round, DEFAULT_FIXED_ROUNDS)
        self.assertEqual(args.label_col, "label_12m_excess")
        self.assertEqual(args.query_col, "query_id")
        self.assertEqual(args.cross_sectional_preprocess, "robust_zscore")
        self.assertEqual(args.preprocess_clip, 5.0)

    def test_final_trainer_uses_fixed_rounds_without_early_stopping(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1", "Q1", "Q2", "Q2", "Q2"],
                "ticker": ["A", "B", "C", "A", "B", "C"],
                "feature_a": [1.0, 0.5, 0.1, 0.2, 0.7, 1.2],
                "feature_b": [0.1, 0.3, 0.5, 1.0, 0.4, 0.2],
                "label_12m_excess": [0.3, 0.1, -0.2, -0.1, 0.2, 0.4],
                "label_outperform": [1, 1, 0, 0, 1, 1],
            }
        )

        _, metrics, predictions = train_final_model(
            frame,
            num_boost_round=2,
            params={
                "objective": "rank:ndcg",
                "eval_metric": ["ndcg@5"],
                "eta": 0.1,
                "max_depth": 2,
                "tree_method": "hist",
                "seed": 42,
            },
            verbose_eval=False,
        )

        self.assertFalse(metrics["early_stopping_enabled"])
        self.assertEqual(metrics["model_selection_rule"], "fixed_round_count_from_walk_forward")
        self.assertEqual(metrics["saved_model_rounds"], 2)
        self.assertEqual(len(predictions), len(frame))
        self.assertIn("prediction", predictions.columns)

    def test_final_model_test_helpers_validate_features_and_top_bottom_summary(self):
        frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2024-03-31"] * 4),
                "ticker": ["A", "B", "C", "D"],
                "sector": ["Tech", "Tech", "Health", "Health"],
                "prediction": [0.9, 0.4, 0.2, -0.1],
                "label_12m_excess": [0.3, 0.1, -0.2, -0.4],
                "feature_a": [1.0, 2.0, 3.0, 4.0],
            }
        )

        _validate_features(frame, ["feature_a"])
        with self.assertRaises(ValueError):
            _validate_features(frame, ["missing_feature"])

        summary = _top_bottom_summary(frame, "label_12m_excess", "rebalance_date", 2)
        self.assertEqual(summary["latest_period"], "2024-03-31")
        self.assertEqual(summary["top_2_mean_label"], 0.2)
        self.assertEqual(summary["bottom_2_mean_label"], -0.30000000000000004)
        self.assertEqual(summary["long_short_spread@2"], 0.5)

    def test_final_model_comparison_sector_exposure_and_overlap(self):
        frame = pd.DataFrame(
            {
                "ticker": ["A", "B", "C", "D", "E"],
                "sector": ["Tech", "Tech", "Health", "Energy", "Energy"],
                "prediction_main": [0.9, 0.7, 0.3, 0.2, 0.1],
                "prediction_challenger": [0.8, 0.1, 0.7, 0.6, 0.2],
            }
        )

        exposure = sector_exposure(frame, "prediction_main", [3])
        exposure_by_sector = dict(zip(exposure["sector"], exposure["count"]))
        self.assertEqual({"Health": 1, "Tech": 2}, exposure_by_sector)

        overlap = prediction_overlap(frame, "prediction_main", "prediction_challenger", [3])
        self.assertEqual(overlap["top_3"]["overlap_count"], 2)
        self.assertAlmostEqual(overlap["top_3"]["overlap_rate_vs_k"], 2 / 3)
        self.assertEqual(overlap["top_3"]["overlap_ids"], ["A", "C"])

    def test_ensemble_rank_normalization_uses_zero_to_one_scale(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1", "Q1"],
                "prediction": [0.1, 0.5, 0.9],
            }
        )

        normalized = rank_normalize_by_query(frame, "prediction")

        self.assertEqual(normalized.tolist(), [0.0, 0.5, 1.0])

    def test_weighted_rank_ensemble_honors_sixty_forty_formula(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1", "Q1"],
                "prediction_main": [0.1, 0.5, 0.9],
                "prediction_challenger": [0.9, 0.5, 0.1],
            }
        )

        scored, method_columns = build_ensemble_predictions(
            frame,
            "prediction_main",
            "prediction_challenger",
        )

        column = method_columns["weighted_rank_60_40"]
        self.assertEqual(scored[column].round(6).tolist(), [0.4, 0.5, 0.6])

    def test_borda_ensemble_is_deterministic_and_rank_direction_correct(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1", "Q1"],
                "ticker": ["A", "B", "C"],
                "prediction_main": [0.1, 0.5, 0.9],
                "prediction_challenger": [0.2, 0.6, 1.0],
            }
        )

        scored, method_columns = build_ensemble_predictions(
            frame,
            "prediction_main",
            "prediction_challenger",
        )

        borda = scored[method_columns["borda_equal"]].tolist()
        self.assertEqual(borda, [0.0, 1.0, 2.0])
        top = scored.sort_values(method_columns["borda_equal"], ascending=False)["ticker"].tolist()[0]
        self.assertEqual(top, "C")

    def test_zscore_average_handles_constant_groups_without_nan(self):
        frame = pd.DataFrame(
            {
                "query_id": ["Q1", "Q1", "Q1"],
                "prediction_main": [0.5, 0.5, 0.5],
                "prediction_challenger": [1.0, 1.0, 1.0],
            }
        )

        z_main = zscore_by_query(frame, "prediction_main")
        scored, method_columns = build_ensemble_predictions(
            frame,
            "prediction_main",
            "prediction_challenger",
        )

        self.assertFalse(z_main.isna().any())
        self.assertEqual(z_main.tolist(), [0.0, 0.0, 0.0])
        self.assertFalse(scored[method_columns["zscore_average_equal"]].isna().any())

    def test_ensemble_selection_keeps_sixty_forty_when_guardrails_pass(self):
        source_metrics = {
            "main": {"label_12m_excess": {"rank_ic": 0.10, "long_short_spread@5": 0.20}},
            "challenger": {"label_12m_excess": {"rank_ic": 0.05, "long_short_spread@5": 0.10}},
        }
        ensemble_metrics = {
            "weighted_rank_60_40": {
                "label_12m_excess": {
                    "rank_ic": 0.06,
                    "long_short_spread@5": 0.11,
                    "ndcg@5": 0.40,
                }
            },
            "borda_equal": {
                "label_12m_excess": {
                    "rank_ic": 0.20,
                    "long_short_spread@5": 0.30,
                    "ndcg@5": 0.50,
                }
            },
        }

        selected = select_ensemble_method(source_metrics, ensemble_metrics)

        self.assertEqual(selected["method"], "weighted_rank_60_40")
        self.assertIn("met guardrails", selected["selection_reason"])

    def test_ensemble_selection_falls_back_to_best_combined_metric(self):
        source_metrics = {
            "main": {"label_12m_excess": {"rank_ic": 0.10, "long_short_spread@5": 0.20}},
            "challenger": {"label_12m_excess": {"rank_ic": 0.05, "long_short_spread@5": 0.10}},
        }
        ensemble_metrics = {
            "weighted_rank_60_40": {
                "label_12m_excess": {
                    "rank_ic": 0.04,
                    "long_short_spread@5": 0.11,
                    "ndcg@5": 0.40,
                }
            },
            "borda_equal": {
                "label_12m_excess": {
                    "rank_ic": 0.08,
                    "long_short_spread@5": 0.25,
                    "ndcg@5": 0.60,
                }
            },
        }

        selected = select_ensemble_method(source_metrics, ensemble_metrics)

        self.assertEqual(selected["method"], "borda_equal")
        self.assertIn("failed guardrails", selected["selection_reason"])

    def test_sector_relative_features_stay_within_date_sector_and_orient_costs(self):
        frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2024-03-31"] * 5 + ["2024-06-30"] * 5 + ["2024-03-31"] * 4),
                "market": ["US"] * 14,
                "sector": ["Technology"] * 10 + ["Financials"] * 4,
                "ticker": [f"T{i}" for i in range(14)],
                "roe": [0.1, 0.2, 0.3, 0.4, 0.5, 0.5, 0.4, 0.3, 0.2, 0.1, 0.9, 0.8, 0.7, 0.6],
                "pe_ratio": [50, 40, 30, 20, 10, 10, 20, 30, 40, 50, 5, 6, 7, 8],
            }
        )

        enriched = add_sector_relative_features(frame, min_peers=5)

        first_period = enriched[enriched["rebalance_date"].eq(pd.Timestamp("2024-03-31"))]
        first_tech = first_period[first_period["sector"].eq("Technology")]
        self.assertAlmostEqual(float(first_tech.loc[first_tech["ticker"].eq("T4"), "roe_sector_percentile"].iloc[0]), 1.0)
        self.assertAlmostEqual(float(first_tech.loc[first_tech["ticker"].eq("T4"), "pe_ratio_sector_percentile"].iloc[0]), 1.0)
        self.assertAlmostEqual(float(first_tech.loc[first_tech["ticker"].eq("T0"), "roe_sector_percentile"].iloc[0]), 0.2)
        self.assertAlmostEqual(float(first_tech.loc[first_tech["ticker"].eq("T0"), "pe_ratio_sector_percentile"].iloc[0]), 0.2)

        second_tech = enriched[enriched["rebalance_date"].eq(pd.Timestamp("2024-06-30"))]
        self.assertAlmostEqual(float(second_tech.loc[second_tech["ticker"].eq("T5"), "roe_sector_percentile"].iloc[0]), 1.0)
        self.assertAlmostEqual(float(second_tech.loc[second_tech["ticker"].eq("T5"), "pe_ratio_sector_percentile"].iloc[0]), 1.0)

        small_group = enriched[enriched["sector"].eq("Financials")]
        self.assertTrue(small_group["roe_sector_percentile"].isna().all())
        self.assertTrue(small_group["pe_ratio_sector_zscore"].isna().all())

    def test_label_variants_and_feature_inference_exclude_all_labels(self):
        frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2024-03-31", "2024-03-31", "2024-03-31"]),
                "sector": ["Technology", "Technology", "Financials"],
                "label_6m_excess": [0.20, 0.00, 0.50],
                "label_12m_excess": [0.10, -0.10, 0.25],
                "roe": [0.1, 0.2, 0.3],
            }
        )

        enriched = add_label_variants(frame)

        self.assertAlmostEqual(enriched.loc[0, "label_blended_6m12m_excess"], 0.16)
        self.assertAlmostEqual(enriched.loc[0, "label_12m_excess_sector_demeaned"], 0.10)
        self.assertAlmostEqual(enriched.loc[1, "label_12m_excess_sector_demeaned"], -0.10)
        self.assertAlmostEqual(enriched.loc[2, "label_blended_6m12m_excess_sector_demeaned"], 0.0)
        self.assertEqual(["roe"], infer_feature_columns(enriched))

    def test_regime_features_use_latest_observation_on_or_before_rebalance_date(self):
        frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2024-03-31", "2024-03-31"]),
                "ticker": ["A", "B"],
            }
        )
        dates = pd.date_range("2023-01-02", periods=320, freq="B")
        close = pd.DataFrame(
            {
                "SPY": [100.0 + idx for idx in range(len(dates))],
                "^VIX": [20.0 + (idx / 100.0) for idx in range(len(dates))],
            },
            index=dates,
        )
        fred_dates = pd.to_datetime(["2023-03-31", "2024-03-29"])
        fred = {
            "dgs10": pd.Series([4.0, 4.5], index=fred_dates),
            "dgs2": pd.Series([3.5, 4.0], index=fred_dates),
            "fed_funds": pd.Series([4.75, 5.25], index=fred_dates),
        }

        def fake_fred(series_id, _start, _end):
            return fred[datasetBuilder.REGIME_FRED_SERIES[series_id]]

        with patch.object(
            regime_features_module, "_download_close_prices", return_value=close
        ), patch.object(
            regime_features_module,
            "_download_fred_series",
            side_effect=fake_fred,
        ):
            enriched = add_regime_features(frame, start="2024-01-01", end="2024-04-01")

        self.assertTrue(enriched["regime_spy_3m_return"].notna().all())
        self.assertAlmostEqual(enriched.loc[0, "regime_yield_curve_10y2y"], 0.5)
        self.assertAlmostEqual(enriched.loc[0, "regime_fed_funds_rate"], 5.25)
        self.assertAlmostEqual(enriched.loc[0, "regime_fed_funds_12m_change"], 0.5)

    def test_regime_features_leave_nan_when_sources_are_missing(self):
        frame = pd.DataFrame(
            {
                "rebalance_date": pd.to_datetime(["2024-03-31"]),
                "ticker": ["A"],
            }
        )

        with patch.object(
            regime_features_module, "_download_close_prices", return_value=pd.DataFrame()
        ), patch.object(
            regime_features_module,
            "_download_fred_series",
            return_value=pd.Series(dtype=float),
        ):
            enriched = add_regime_features(frame, start="2024-01-01", end="2024-04-01")

        regime_cols = [column for column in enriched.columns if column.startswith("regime_")]
        self.assertTrue(regime_cols)
        self.assertTrue(enriched[regime_cols].isna().all().all())

    def test_checkpoint_streaming_enriches_and_writes_final_parquet(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            checkpoint_dir = Path(tmpdir) / "checkpoints"
            checkpoint_dir.mkdir()
            output_path = Path(tmpdir) / "final.parquet"
            frame = pd.DataFrame(
                {
                    "rebalance_date": pd.to_datetime(["2024-03-31"] * 5),
                    "ticker": [f"T{i}" for i in range(5)],
                    "market": ["US"] * 5,
                    "sector": ["Financials"] * 5,
                    "market_cap": [100, 200, 300, 400, 500],
                    "query_id": ["20240331"] * 5,
                    "query_id_mkt": ["20240331_US"] * 5,
                    "query_id_sector": ["20240331_US_Financials"] * 5,
                    "roe": [0.1, 0.2, 0.3, 0.4, 0.5],
                    "pe_ratio": [50, 40, 30, 20, 10],
                    "label_6m_excess": [0.1, 0.2, 0.0, -0.1, 0.3],
                    "label_12m_excess": [0.2, 0.1, 0.0, -0.2, 0.4],
                    "label_outperform": [1, 1, 0, 0, 1],
                }
            )
            checkpoint = _write_checkpoint(frame, str(checkpoint_dir), pd.Timestamp("2024-03-31"))

            enriched = _stream_enriched_checkpoints_to_parquet(
                raw_checkpoint_paths=[checkpoint],
                output_path=str(output_path),
                start="2024-01-01",
                end="2024-04-01",
                include_regime_features=False,
            )

            saved = pd.read_parquet(output_path)
            self.assertEqual(len(saved), 5)
            self.assertEqual(len(enriched), 5)
            self.assertIn("roe_sector_percentile", saved.columns)
            self.assertIn("label_blended_6m12m_excess", saved.columns)
            self.assertAlmostEqual(float(saved["pe_ratio_sector_percentile"].max()), 1.0)


if __name__ == "__main__":
    unittest.main()
