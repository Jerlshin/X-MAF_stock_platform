"""Download NSE raw files used by the India bhavcopy LambdaMART pipeline.

The downloader is intentionally raw-file first. It saves official NSE archive
CSV/ZIP files, builds small normalized helper inputs for benchmark/current
membership, and can optionally call prepare_india_bhavcopy_stores to produce
the parquet stores consumed by datasetBuilder.
"""

from __future__ import annotations

import argparse
import json
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable

import pandas as pd
import requests

from investment_research.platform.paths import INDIA_DATASETS_ROOT


NSE_HOME_URL = "https://www.nseindia.com/"
BHAVCOPY_URL_TEMPLATES = (
    "https://archives.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
    "https://www.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
    "https://www1.nseindia.com/content/historical/EQUITIES/{year}/{mon}/cm{day}{mon}{year}bhav.csv.zip",
)
UDIFF_BHAVCOPY_START = date(2024, 7, 8)
UDIFF_BHAVCOPY_URL_TEMPLATE = (
    "https://nsearchives.nseindia.com/content/cm/"
    "BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"
)
SEC_BHAVDATA_URL_TEMPLATES = (
    "https://archives.nseindia.com/products/content/sec_bhavdata_full_{day}{month}{year}.csv",
    "https://www.nseindia.com/products/content/sec_bhavdata_full_{day}{month}{year}.csv",
)
INDEX_CLOSE_URL_TEMPLATES = (
    "https://archives.nseindia.com/content/indices/ind_close_all_{day}{month}{year}.csv",
    "https://www.nseindia.com/content/indices/ind_close_all_{day}{month}{year}.csv",
)
NIFTY500_CONSTITUENT_URLS = (
    "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
    "https://www.nseindia.com/content/indices/ind_nifty500list.csv",
)

NSE_HEADERS = {
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
    "Connection": "keep-alive",
    "Referer": "https://www.nseindia.com/",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
    ),
    "X-Requested-With": "XMLHttpRequest",
}


@dataclass(frozen=True)
class DownloadTarget:
    target_date: date | None
    urls: tuple[str, ...]
    output_path: Path
    kind: str
    validate_as: str


@dataclass(frozen=True)
class DownloadResult:
    kind: str
    path: str
    status: str
    url: str
    bytes_written: int
    error: str


def _date_years_before(anchor: date, years: int) -> date:
    try:
        return anchor.replace(year=anchor.year - years)
    except ValueError:
        return anchor.replace(month=2, day=28, year=anchor.year - years)


def _parse_date(value: str | None, default: date) -> date:
    if not value:
        return default
    return date.fromisoformat(value)


def _date_tokens(target: date) -> dict[str, str | int]:
    return {
        "year": target.year,
        "mon": target.strftime("%b").upper(),
        "day": target.strftime("%d"),
        "month": target.strftime("%m"),
    }


def bhavcopy_filename(target: date) -> str:
    if target >= UDIFF_BHAVCOPY_START:
        return f"BhavCopy_NSE_CM_0_0_0_{target.strftime('%Y%m%d')}_F_0000.csv.zip"
    return f"cm{target.strftime('%d')}{target.strftime('%b').upper()}{target.year}bhav.csv.zip"


def sec_bhavdata_filename(target: date) -> str:
    return f"sec_bhavdata_full_{target.strftime('%d%m%Y')}.csv"


def index_close_filename(target: date) -> str:
    return f"ind_close_all_{target.strftime('%d%m%Y')}.csv"


def bhavcopy_urls(target: date) -> tuple[str, ...]:
    if target >= UDIFF_BHAVCOPY_START:
        return (UDIFF_BHAVCOPY_URL_TEMPLATE.format(yyyymmdd=target.strftime("%Y%m%d")),)
    tokens = _date_tokens(target)
    return tuple(template.format(**tokens) for template in BHAVCOPY_URL_TEMPLATES)


def sec_bhavdata_urls(target: date) -> tuple[str, ...]:
    tokens = _date_tokens(target)
    return tuple(template.format(**tokens) for template in SEC_BHAVDATA_URL_TEMPLATES)


def index_close_urls(target: date) -> tuple[str, ...]:
    tokens = _date_tokens(target)
    return tuple(template.format(**tokens) for template in INDEX_CLOSE_URL_TEMPLATES)


def business_days(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError("--end must be on or after --start")
    return [item.date() for item in pd.bdate_range(start=start, end=end)]


def _warm_nse_cookies(timeout: float, verify_tls: bool) -> dict:
    try:
        response = requests.get(NSE_HOME_URL, headers=NSE_HEADERS, timeout=timeout, verify=verify_tls)
        return requests.utils.dict_from_cookiejar(response.cookies)
    except Exception:
        return {}


def _valid_payload(payload: bytes, validate_as: str) -> tuple[bool, str]:
    if not payload:
        return False, "empty response"
    lower_prefix = payload[:256].lower()
    if b"<html" in lower_prefix or b"access denied" in lower_prefix:
        return False, "response looked like HTML/access-denied page"
    if validate_as == "zip":
        try:
            with zipfile.ZipFile(PathBytes(payload)) as archive:
                if not any(name.lower().endswith(".csv") for name in archive.namelist()):
                    return False, "zip contained no CSV"
        except Exception as exc:
            return False, f"invalid zip: {exc}"
    return True, ""


class PathBytes:
    """Small file-like wrapper for validating in-memory zip bytes."""

    def __init__(self, payload: bytes):
        from io import BytesIO

        self._handle = BytesIO(payload)

    def read(self, *args, **kwargs):
        return self._handle.read(*args, **kwargs)

    def seek(self, *args, **kwargs):
        return self._handle.seek(*args, **kwargs)

    def tell(self):
        return self._handle.tell()

    def seekable(self):
        return True


def _download_one(
    target: DownloadTarget,
    *,
    timeout: float,
    verify_tls: bool,
    retries: int,
    force: bool,
    cookies: dict,
) -> DownloadResult:
    if target.output_path.exists() and not force:
        try:
            existing_payload = target.output_path.read_bytes()
            valid, _ = _valid_payload(existing_payload, target.validate_as)
        except OSError:
            valid = False
        if valid:
            return DownloadResult(
                target.kind,
                str(target.output_path),
                "exists",
                "",
                target.output_path.stat().st_size,
                "",
            )

    errors = []
    for attempt in range(max(1, retries)):
        for url in target.urls:
            try:
                response = requests.get(
                    url,
                    headers=NSE_HEADERS,
                    cookies=cookies,
                    timeout=timeout,
                    verify=verify_tls,
                )
                if response.status_code != 200:
                    errors.append(f"{url}: HTTP {response.status_code}")
                    continue
                ok, error = _valid_payload(response.content, target.validate_as)
                if not ok:
                    errors.append(f"{url}: {error}")
                    continue
                target.output_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = target.output_path.with_suffix(target.output_path.suffix + ".tmp")
                tmp_path.write_bytes(response.content)
                tmp_path.replace(target.output_path)
                return DownloadResult(
                    target.kind,
                    str(target.output_path),
                    "downloaded",
                    url,
                    len(response.content),
                    "",
                )
            except Exception as exc:
                errors.append(f"{url}: {type(exc).__name__}: {exc}")
        if attempt + 1 < retries:
            time.sleep(min(5.0, 0.5 * (attempt + 1)))
    return DownloadResult(target.kind, str(target.output_path), "missing", "", 0, " | ".join(errors[-4:]))


def _download_targets(
    targets: list[DownloadTarget],
    *,
    workers: int,
    timeout: float,
    verify_tls: bool,
    retries: int,
    force: bool,
    sleep_seconds: float,
    progress_every: int,
    quiet: bool,
) -> list[DownloadResult]:
    total = len(targets)
    if total == 0:
        if not quiet:
            print("No NSE download targets selected.", flush=True)
        return []
    if not quiet:
        print(
            f"Downloading {total} NSE targets with {max(1, workers)} workers "
            f"(retries={retries}, timeout={timeout}s)",
            flush=True,
        )
        print("Warming NSE session cookies ...", flush=True)
    cookies = _warm_nse_cookies(timeout=timeout, verify_tls=verify_tls)
    if not quiet:
        print(f"NSE session ready; cookies={len(cookies)}", flush=True)
    results: list[DownloadResult] = []
    status_counts = {"downloaded": 0, "exists": 0, "missing": 0}
    started_at = time.monotonic()
    executor = ThreadPoolExecutor(max_workers=max(1, workers))
    futures = {}
    try:
        futures = {
            executor.submit(
                _download_one,
                target,
                timeout=timeout,
                verify_tls=verify_tls,
                retries=retries,
                force=force,
                cookies=cookies,
            ): target
            for target in targets
        }
        for future in as_completed(futures):
            result = future.result()
            results.append(result)
            status_counts[result.status] = status_counts.get(result.status, 0) + 1
            completed = len(results)
            should_report = (
                not quiet
                and (
                    completed == 1
                    or completed == total
                    or result.status == "missing"
                    or (progress_every > 0 and completed % progress_every == 0)
                )
            )
            if should_report:
                elapsed = max(0.001, time.monotonic() - started_at)
                rate = completed / elapsed
                print(
                    "progress "
                    f"{completed}/{total} "
                    f"({completed / total * 100.0:.1f}%) | "
                    f"downloaded={status_counts.get('downloaded', 0)} "
                    f"exists={status_counts.get('exists', 0)} "
                    f"missing={status_counts.get('missing', 0)} | "
                    f"{rate:.2f} files/s | "
                    f"latest={Path(result.path).name} [{result.status}]",
                    flush=True,
                )
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)
    except KeyboardInterrupt:
        for future in futures:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)
        if not quiet:
            print(
                "Download interrupted. Completed files are preserved; rerun the same command to resume.",
                flush=True,
            )
        raise
    else:
        executor.shutdown(wait=True)
    return sorted(results, key=lambda item: (item.kind, item.path))


def _column_lookup(frame: pd.DataFrame) -> dict[str, str]:
    return {str(column).strip().lower(): column for column in frame.columns}


def _first_column(frame: pd.DataFrame, candidates: Iterable[str]) -> str | None:
    lookup = _column_lookup(frame)
    for candidate in candidates:
        column = lookup.get(candidate.lower())
        if column:
            return column
    return None


def _normalize_index_name(value: object) -> str:
    return " ".join(str(value or "").strip().upper().split())


def build_benchmark_levels_from_index_close(
    raw_index_dir: Path,
    output_path: Path,
    *,
    benchmark: str = "nifty500",
    index_name: str = "NIFTY 500",
) -> dict:
    files = sorted(raw_index_dir.glob("ind_close_all_*.csv"))
    rows = []
    wanted = _normalize_index_name(index_name)
    errors = {}
    for path in files:
        try:
            frame = pd.read_csv(path)
            name_col = _first_column(frame, ("Index Name", "INDEX_NAME", "index"))
            date_col = _first_column(frame, ("Index Date", "INDEX_DATE", "date"))
            close_col = _first_column(frame, ("Closing Index Value", "CLOSE", "close", "Close"))
            if not name_col or not date_col or not close_col:
                raise ValueError("missing index name/date/close columns")
            usable = frame[frame[name_col].map(_normalize_index_name).eq(wanted)]
            if usable.empty:
                continue
            for _, item in usable.iterrows():
                rows.append(
                    {
                        "date": pd.to_datetime(item[date_col], errors="coerce", dayfirst=True),
                        "benchmark": benchmark,
                        "level": pd.to_numeric(item[close_col], errors="coerce"),
                    }
                )
        except Exception as exc:
            errors[str(path)] = str(exc)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    result = pd.DataFrame(rows, columns=["date", "benchmark", "level"])
    result = result.dropna(subset=["date", "level"]).drop_duplicates(subset=["date", "benchmark"])
    result = result.sort_values(["benchmark", "date"])
    result.to_csv(output_path, index=False)
    return {
        "path": str(output_path),
        "rows": int(len(result)),
        "first_date": result["date"].min().date().isoformat() if not result.empty else None,
        "last_date": result["date"].max().date().isoformat() if not result.empty else None,
        "source_files": int(len(files)),
        "parse_errors": errors,
    }


def build_current_membership_from_constituents(
    constituent_csv: Path,
    output_path: Path,
    *,
    effective_from: date,
    index_name: str = "NIFTY 500",
) -> dict:
    frame = pd.read_csv(constituent_csv)
    symbol_col = _first_column(frame, ("Symbol", "SYMBOL"))
    if not symbol_col:
        raise ValueError(f"{constituent_csv} missing Symbol column")
    isin_col = _first_column(frame, ("ISIN Code", "ISIN", "isin_code"))
    company_col = _first_column(frame, ("Company Name", "Company", "Name"))
    sector_col = _first_column(frame, ("Sector", "Industry", "Macro-Economic Sector", "Basic Industry"))
    industry_col = _first_column(frame, ("Industry", "Basic Industry"))
    rows = []
    for _, item in frame.iterrows():
        symbol = str(item.get(symbol_col, "")).strip().upper()
        if not symbol:
            continue
        sector = str(item.get(sector_col, "")).strip() if sector_col else ""
        rows.append(
            {
                "ticker": f"{symbol}.NS",
                "isin": str(item.get(isin_col, "")).strip() if isin_col else "",
                "nse_symbol": symbol,
                "bse_code": "",
                "company_name": str(item.get(company_col, "")).strip() if company_col else "",
                "sector": sector,
                "industry": str(item.get(industry_col, "")).strip() if industry_col else sector,
                "source_sector": sector,
                "index_name": index_name,
                "effective_from": effective_from.isoformat(),
                "effective_to": "",
            }
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(output_path, index=False)
    return {
        "path": str(output_path),
        "rows": int(len(rows)),
        "warning": "Current-constituent bootstrap only. Do not use as PIT history for production training.",
    }


def _summarize_results(results: list[DownloadResult]) -> dict:
    summary = {}
    for kind in sorted({item.kind for item in results}):
        items = [item for item in results if item.kind == kind]
        summary[kind] = {
            "requested": len(items),
            "downloaded": sum(1 for item in items if item.status == "downloaded"),
            "exists": sum(1 for item in items if item.status == "exists"),
            "missing": sum(1 for item in items if item.status == "missing"),
            "errors_sample": [item.error for item in items if item.error][:10],
        }
    return summary


def _build_targets(args: argparse.Namespace, start: date, end: date, output_dir: Path) -> list[DownloadTarget]:
    dates = business_days(start, end)
    targets: list[DownloadTarget] = []
    if not args.skip_bhavcopy:
        bhavcopy_dir = output_dir / "raw_bhavcopy"
        targets.extend(
            DownloadTarget(
                target_date=item,
                urls=bhavcopy_urls(item),
                output_path=bhavcopy_dir / bhavcopy_filename(item),
                kind="bhavcopy",
                validate_as="zip",
            )
            for item in dates
        )
    if not args.skip_sec_bhavdata:
        sec_dir = output_dir / "raw_sec_bhavdata"
        targets.extend(
            DownloadTarget(
                target_date=item,
                urls=sec_bhavdata_urls(item),
                output_path=sec_dir / sec_bhavdata_filename(item),
                kind="sec_bhavdata",
                validate_as="csv",
            )
            for item in dates
        )
    if not args.skip_index_close:
        index_dir = output_dir / "raw_index_close"
        targets.extend(
            DownloadTarget(
                target_date=item,
                urls=index_close_urls(item),
                output_path=index_dir / index_close_filename(item),
                kind="index_close",
                validate_as="csv",
            )
            for item in dates
        )
    if not args.skip_current_membership:
        targets.append(
            DownloadTarget(
                target_date=None,
                urls=NIFTY500_CONSTITUENT_URLS,
                output_path=output_dir / "current" / "ind_nifty500list.csv",
                kind="current_membership",
                validate_as="csv",
            )
        )
    return targets


def run(args: argparse.Namespace) -> dict:
    end = _parse_date(args.end, date.today())
    start = _parse_date(args.start, _date_years_before(end, args.lookback_years))
    output_dir = Path(args.output_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    targets = _build_targets(args, start, end, output_dir)
    results = _download_targets(
        targets,
        workers=args.workers,
        timeout=args.timeout,
        verify_tls=not args.no_verify_tls,
        retries=args.retries,
        force=args.force,
        sleep_seconds=args.sleep_seconds,
        progress_every=getattr(args, "progress_every", 25),
        quiet=getattr(args, "quiet", False),
    )

    derived = {}
    benchmark_input = None
    membership_input = None
    if not args.skip_index_close:
        benchmark_path = output_dir / "benchmark_levels.csv"
        derived["benchmark"] = build_benchmark_levels_from_index_close(
            output_dir / "raw_index_close",
            benchmark_path,
            benchmark=args.benchmark,
            index_name=args.index_name,
        )
        if derived["benchmark"]["rows"] > 0:
            benchmark_input = str(benchmark_path)

    constituent_path = output_dir / "current" / "ind_nifty500list.csv"
    if args.bootstrap_current_membership and constituent_path.exists():
        membership_path = output_dir / "pit_membership_BOOTSTRAP_CURRENT_ONLY.csv"
        derived["membership_bootstrap"] = build_current_membership_from_constituents(
            constituent_path,
            membership_path,
            effective_from=start,
            index_name=args.index_name,
        )
        membership_input = str(membership_path)

    store_manifest = None
    if args.prepare_stores:
        # Deferred, and reachable only through the `--prepare-stores` flag on
        # this tool's own CLI. Building the offline bhavcopy dataset stores is
        # research, not ingestion: the runtime India pipeline sets
        # prepare_stores=False (india_pipeline.py), so the training stack never
        # enters the runtime import closure. Keeping it lazy is what makes that
        # true rather than merely intended.
        from investment_research.research.datasets.prepare_india_bhavcopy_stores import (
            run as prepare_bhavcopy_stores,
        )

        store_output_dir = Path(args.store_output_dir).expanduser().resolve()
        store_manifest = prepare_bhavcopy_stores(
            SimpleNamespace(
                output_dir=str(store_output_dir),
                raw_bhavcopy_dir=str(output_dir / "raw_bhavcopy"),
                raw_sec_bhavdata_dir=str(output_dir / "raw_sec_bhavdata"),
                membership_input=membership_input or args.membership_input,
                benchmark_input=benchmark_input or args.benchmark_input,
                corporate_actions_input=args.corporate_actions_input,
            )
        )

    manifest = {
        "created_at": datetime.now().isoformat(),
        "start": start.isoformat(),
        "end": end.isoformat(),
        "output_dir": str(output_dir),
        "download_summary": _summarize_results(results),
        "derived": derived,
        "store_manifest": store_manifest,
        "notes": [
            "Weekend/holiday dates will appear as missing because NSE does not publish daily files for them.",
            "Current Nifty 500 constituents are not PIT membership history.",
        ],
    }
    manifest_path = output_dir / "download_manifest.json"
    temporary = manifest_path.with_suffix(manifest_path.suffix + ".tmp")
    temporary.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    temporary.replace(manifest_path)
    return manifest


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Download official NSE raw files for the India bhavcopy dataset build.")
    parser.add_argument("--start", default=None, help="Start date YYYY-MM-DD. Defaults to --lookback-years before --end")
    parser.add_argument("--end", default=None, help="End date YYYY-MM-DD. Defaults to today")
    parser.add_argument("--lookback-years", type=int, default=20, help="Lookback used when --start is omitted")
    parser.add_argument("--output-dir", default=str(INDIA_DATASETS_ROOT / "raw" / "nse"), help="Directory for downloaded raw NSE files")
    parser.add_argument("--workers", type=int, default=4, help="Parallel download workers")
    parser.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout per request")
    parser.add_argument("--retries", type=int, default=2, help="Attempts per target")
    parser.add_argument("--sleep-seconds", type=float, default=0.0, help="Optional delay after each completed target")
    parser.add_argument("--progress-every", type=int, default=25, help="Print progress every N completed targets; 0 prints only first/missing/final")
    parser.add_argument("--quiet", action="store_true", help="Suppress progress output and print only the final manifest")
    parser.add_argument("--force", action="store_true", help="Redownload files that already exist")
    parser.add_argument("--no-verify-tls", action="store_true", help="Disable TLS verification if local certifi is broken")
    parser.add_argument("--skip-bhavcopy", action="store_true", help="Do not download equity bhavcopy ZIP files")
    parser.add_argument("--skip-sec-bhavdata", action="store_true", help="Do not download full security bhavdata CSV files")
    parser.add_argument("--skip-index-close", action="store_true", help="Do not download daily all-index close CSV files")
    parser.add_argument("--skip-current-membership", action="store_true", help="Do not download current Nifty 500 constituents")
    parser.add_argument("--benchmark", default="nifty500", help="Benchmark id written to benchmark_levels.csv")
    parser.add_argument("--index-name", default="NIFTY 500", help="NSE index name for benchmark/current membership")
    parser.add_argument(
        "--bootstrap-current-membership",
        action="store_true",
        help="Create a current-constituent membership CSV for smoke tests only; this is not PIT history.",
    )
    parser.add_argument("--prepare-stores", action="store_true", help="Run prepare_india_bhavcopy_stores after download")
    parser.add_argument("--store-output-dir", default=str(INDIA_DATASETS_ROOT / "bhavcopy_stores"), help="Output directory for prepared parquet stores")
    parser.add_argument("--membership-input", default=None, help="Real PIT membership CSV/parquet for --prepare-stores")
    parser.add_argument("--benchmark-input", default=None, help="Override benchmark input CSV/parquet for --prepare-stores")
    parser.add_argument("--corporate-actions-input", default=None, help="Optional corporate action factor CSV/parquet")
    return parser


def main() -> None:
    args = build_arg_parser().parse_args()
    manifest = run(args)
    print(json.dumps(manifest, indent=2, default=str))


if __name__ == "__main__":
    main()
