"""Bounded, read-only contract probe for IndianAPI's live index endpoint."""

from __future__ import annotations

import argparse
import json

from investment_research.platform.settings.india_provider import load_india_data_settings
from investment_research.data.acquisition.india.indianapi_client import IndianApiClient
from investment_research.data.acquisition.india.parsers.normalized import parse_indices
from investment_research.data.store.engine import get_engine
from investment_research.data.store.repositories.lineage import RawPayloadRepository


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exchange", default="NSE", choices=("NSE", "BSE"))
    parser.add_argument("--index-type", default="POPULAR", choices=("POPULAR", "SECTOR"))
    args = parser.parse_args()

    settings = load_india_data_settings()
    client = IndianApiClient(
        settings,
        raw_payload_repository=RawPayloadRepository(get_engine()),
    )
    response = client.request(
        "indices",
        params={"exchange": args.exchange, "index_type": args.index_type},
    )
    parsed = parse_indices(
        response.payload,
        fetched_at=response.fetched_at,
        raw_payload_id=response.raw_payload_id,
    )
    names = sorted({record.index_code for record in parsed.records})
    output = {
        "record_count": len(parsed.records),
        "index_names": names,
        "has_nifty_50": "NIFTY 50" in names,
        "has_india_vix": "INDIA VIX" in names,
        "observed_at": sorted({record.observed_at.isoformat() for record in parsed.records}),
        "warnings": list(parsed.warnings),
        "raw_payload_id": response.raw_payload_id,
    }
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0 if output["has_nifty_50"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
