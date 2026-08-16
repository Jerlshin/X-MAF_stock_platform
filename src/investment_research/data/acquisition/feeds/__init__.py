"""News, social, and transcript feeders, plus the unified aggregator.

Each feeder normalises one source into `IngestedSignal`; the aggregator
deduplicates, orders, and reports per-source status.
"""
