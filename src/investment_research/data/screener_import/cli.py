"""CLI for authorized Screener-format CSV/XLSX imports."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from investment_research.data.screener_import.store import (
    DEFAULT_SCREENER_IMPORT_DB_PATH,
    ScreenerImportStore,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="investment-research-screener-import",
        description="Import authorized operator-provided data. HTML scraping is not supported.",
    )
    parser.add_argument("--db", default=str(DEFAULT_SCREENER_IMPORT_DB_PATH))
    subparsers = parser.add_subparsers(dest="command", required=True)
    importer = subparsers.add_parser("import")
    importer.add_argument("path")
    importer.add_argument(
        "--kind",
        choices=("fundamentals", "shareholding"),
        help="Required for CSV; XLSX uses canonical sheet names.",
    )
    subparsers.add_parser("status")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        store = ScreenerImportStore(args.db)
        if args.command == "status":
            payload = store.status()
        else:
            path = Path(args.path).expanduser()
            suffix = path.suffix.lower()
            if suffix == ".csv":
                if not args.kind:
                    raise ValueError("--kind is required for CSV imports")
                payload = store.import_csv(path, kind=args.kind)
            elif suffix in {".xlsx", ".xlsm"}:
                payload = store.import_xlsx(path)
            else:
                raise ValueError("import path must be CSV or XLSX")
        print(json.dumps({"status": "ok", "result": payload}, indent=2, sort_keys=True))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}, indent=2, sort_keys=True))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
