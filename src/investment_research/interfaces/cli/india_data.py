"""`investment-research-india-data` — run the India ingestion bootstrap.

A keyboard interrupt is not an error here: the pipeline checkpoints each stage,
so stopping and re-running the same command resumes. Exit code 130 says the
operator stopped it; 1 says it failed.
"""

from __future__ import annotations

from investment_research.data.ingestion.india_pipeline import build_arg_parser, run_pipeline


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        run_pipeline(args)
    except KeyboardInterrupt:
        print("Pipeline stopped safely. Run the same command to resume.", flush=True)
        return 130
    except Exception as exc:
        print(f"Pipeline failed: {type(exc).__name__}: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
