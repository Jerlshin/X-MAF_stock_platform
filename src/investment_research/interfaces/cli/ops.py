"""`investment-research-india-ops` — scheduled ingestion, backup, and retention.

The environment is loaded before the parser runs: these commands are the ones
operators invoke from cron, where no shell profile has sourced the dotenv.
"""

from __future__ import annotations

from investment_research.data.ingestion.scheduler import build_arg_parser
from investment_research.platform.environment import load_project_environment


def main(argv: list[str] | None = None) -> int:
    load_project_environment()
    args = build_arg_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
