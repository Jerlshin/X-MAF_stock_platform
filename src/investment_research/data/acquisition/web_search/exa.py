"""Small REST client for EXA with strict validation and response metadata."""

from __future__ import annotations

import math
import os
import re
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping
from urllib.parse import urlparse

import requests


EXA_SEARCH_ENDPOINT = "https://api.exa.ai/search"
MAX_RESULTS_PER_SEARCH = 25
MAX_CONTENT_CHARS = 8_000
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)


def _utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _domain(url: str) -> str:
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
        return ""
    return (parsed.hostname or "").lower().removeprefix("www.")


def _normalize_domain(value: Any) -> str:
    text = str(value or "").strip().lower()
    if not text:
        return ""
    if "://" in text:
        text = _domain(text)
    text = text.removeprefix("www.").rstrip(".")
    if not _DOMAIN_RE.fullmatch(text):
        raise ValueError(f"invalid domain: {value!r}")
    return text


def _normalize_domains(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted({_normalize_domain(value) for value in values if str(value or "").strip()}))


def _domain_allowed(host: str, domains: tuple[str, ...]) -> bool:
    if not domains:
        return True
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)


def _domains_overlap(left: str, right: str) -> bool:
    return left == right or left.endswith(f".{right}") or right.endswith(f".{left}")


def _cost_total(body: Mapping[str, Any]) -> float | None:
    cost = body.get("costDollars")
    if isinstance(cost, Mapping):
        cost = cost.get("total")
    if cost is None:
        return None
    try:
        parsed = float(cost)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


@dataclass(frozen=True)
class ExaResult:
    result_id: str
    title: str
    url: str
    published_at: datetime
    text: str
    highlights: tuple[str, ...]
    domain: str
    request_id: str = ""
    summary: str = ""


@dataclass(frozen=True)
class ExaSearchResponse:
    """One EXA response; cost is deliberately response-level, never per article."""

    results: tuple[ExaResult, ...]
    request_id: str = ""
    search_type: str = ""
    cost_usd: float | None = None
    cache_hit: bool = False
    raw_result_count: int = 0
    rejection_counts: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class _SearchArgs:
    query: str
    start: datetime
    end: datetime
    include_domains: tuple[str, ...]
    exclude_domains: tuple[str, ...]
    num_results: int
    category: str | None
    max_content_chars: int
    include_text: str | None
    user_location: str | None
    max_age_hours: int | None
    summary_query: str | None

    @property
    def cache_key(self) -> tuple[Any, ...]:
        return (
            self.query,
            self.start.isoformat(),
            self.end.isoformat(),
            self.include_domains,
            self.exclude_domains,
            self.num_results,
            self.category,
            self.max_content_chars,
            self.include_text,
            self.user_location,
            self.max_age_hours,
            self.summary_query,
        )


class ExaSearchClient:
    """One-call EXA search client; it never invents missing publication dates."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        session: requests.Session | None = None,
        timeout: tuple[float, float] = (4.0, 15.0),
        cache_ttl_seconds: int = 300,
    ) -> None:
        self.api_key = (api_key if api_key is not None else os.getenv("EXA_API_KEY", "")).strip()
        self.session = session or requests.Session()
        self.timeout = timeout
        self.cache_ttl_seconds = max(0, int(cache_ttl_seconds))
        self._cache: dict[tuple[Any, ...], tuple[float, ExaSearchResponse]] = {}
        self._lock = threading.RLock()

    @property
    def available(self) -> bool:
        lowered = self.api_key.lower()
        return bool(self.api_key) and "your_" not in lowered and "replace" not in lowered

    @staticmethod
    def _validated_args(
        query: str,
        *,
        start_published_date: datetime,
        end_published_date: datetime,
        include_domains: Iterable[str] = (),
        exclude_domains: Iterable[str] = (),
        num_results: int = 10,
        category: str | None = None,
        max_content_chars: int = 3_000,
        include_text: str | None = None,
        user_location: str | None = None,
        max_age_hours: int | None = None,
        summary_query: str | None = None,
    ) -> _SearchArgs:
        clean_query = " ".join(str(query or "").split())
        if not clean_query:
            raise ValueError("query must not be empty")
        if not isinstance(start_published_date, datetime) or not isinstance(end_published_date, datetime):
            raise TypeError("publication dates must be datetime values")
        start_value = start_published_date
        end_value = end_published_date
        if start_value.tzinfo is None:
            start_value = start_value.replace(tzinfo=timezone.utc)
        if end_value.tzinfo is None:
            end_value = end_value.replace(tzinfo=timezone.utc)
        start = start_value.astimezone(timezone.utc)
        end = end_value.astimezone(timezone.utc)
        if start > end:
            raise ValueError("start_published_date must not be after end_published_date")

        included = _normalize_domains(include_domains)
        excluded = _normalize_domains(exclude_domains)
        conflicts = sorted(
            {left for left in included for right in excluded if _domains_overlap(left, right)}
        )
        if conflicts:
            raise ValueError(f"include_domains and exclude_domains conflict: {', '.join(conflicts)}")

        phrase = " ".join(str(include_text or "").split()) or None
        if phrase and len(phrase.split()) > 5:
            raise ValueError("include_text must contain at most five words")

        location = str(user_location or "").strip().upper() or None
        if location and not re.fullmatch(r"[A-Z]{2}", location):
            raise ValueError("user_location must be a two-letter country code")

        age: int | None = None
        if max_age_hours is not None:
            if isinstance(max_age_hours, bool):
                raise ValueError("max_age_hours must be a non-negative integer")
            try:
                age = int(max_age_hours)
            except (TypeError, ValueError) as exc:
                raise ValueError("max_age_hours must be a non-negative integer") from exc
            if age < 0 or float(max_age_hours) != age:
                raise ValueError("max_age_hours must be a non-negative integer")

        clean_category = " ".join(str(category or "").split()) or None
        clean_summary_query = " ".join(str(summary_query or "").split()) or None
        return _SearchArgs(
            query=clean_query,
            start=start,
            end=end,
            include_domains=included,
            exclude_domains=excluded,
            num_results=max(1, min(int(num_results), MAX_RESULTS_PER_SEARCH)),
            category=clean_category,
            max_content_chars=max(200, min(int(max_content_chars), MAX_CONTENT_CHARS)),
            include_text=phrase,
            user_location=location,
            max_age_hours=age,
            summary_query=clean_summary_query,
        )

    def _cached_response(self, args: _SearchArgs) -> ExaSearchResponse | None:
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(args.cache_key)
            if cached and now - cached[0] <= self.cache_ttl_seconds:
                return replace(cached[1], cache_hit=True)
            if cached:
                self._cache.pop(args.cache_key, None)
        return None

    def is_cached(self, query: str, **kwargs: Any) -> bool:
        """Return whether the exact validated request can avoid a remote call."""

        args = self._validated_args(query, **kwargs)
        return self._cached_response(args) is not None

    def get_cached_response(self, query: str, **kwargs: Any) -> ExaSearchResponse | None:
        """Return an exact cached response without any possibility of network I/O."""

        args = self._validated_args(query, **kwargs)
        return self._cached_response(args)

    def search(self, query: str, **kwargs: Any) -> list[ExaResult]:
        """Compatibility API returning only accepted results."""

        return list(self.search_with_metadata(query, **kwargs).results)

    def search_with_metadata(
        self,
        query: str,
        *,
        start_published_date: datetime,
        end_published_date: datetime,
        include_domains: Iterable[str] = (),
        exclude_domains: Iterable[str] = (),
        num_results: int = 10,
        category: str | None = None,
        max_content_chars: int = 3_000,
        include_text: str | None = None,
        user_location: str | None = None,
        max_age_hours: int | None = None,
        summary_query: str | None = None,
    ) -> ExaSearchResponse:
        if not self.available:
            raise RuntimeError("EXA_API_KEY is missing or is a placeholder")
        args = self._validated_args(
            query,
            start_published_date=start_published_date,
            end_published_date=end_published_date,
            include_domains=include_domains,
            exclude_domains=exclude_domains,
            num_results=num_results,
            category=category,
            max_content_chars=max_content_chars,
            include_text=include_text,
            user_location=user_location,
            max_age_hours=max_age_hours,
            summary_query=summary_query,
        )
        cached = self._cached_response(args)
        if cached is not None:
            return cached

        payload: dict[str, Any] = {
            "query": args.query,
            "type": "auto",
            "numResults": args.num_results,
            "startPublishedDate": args.start.isoformat().replace("+00:00", "Z"),
            "endPublishedDate": args.end.isoformat().replace("+00:00", "Z"),
            "contents": {
                "text": {"maxCharacters": args.max_content_chars},
                "highlights": {"maxCharacters": min(args.max_content_chars, 2_000)},
            },
        }
        if args.summary_query:
            # Abstractive, query-tailored summary (Exa generates this via an LLM).
            payload["contents"]["summary"] = {"query": args.summary_query}
        if args.include_domains:
            payload["includeDomains"] = list(args.include_domains)
        if args.exclude_domains:
            payload["excludeDomains"] = list(args.exclude_domains)
        if args.category:
            payload["category"] = args.category
        if args.include_text:
            payload["includeText"] = [args.include_text]
        if args.user_location:
            payload["userLocation"] = args.user_location
        if args.max_age_hours is not None:
            payload["maxAgeHours"] = args.max_age_hours

        response = self.session.post(
            EXA_SEARCH_ENDPOINT,
            headers={"x-api-key": self.api_key, "content-type": "application/json"},
            json=payload,
            timeout=self.timeout,
        )
        response.raise_for_status()
        try:
            body = response.json()
        except (TypeError, ValueError) as exc:
            raise ValueError("EXA response is not valid JSON") from exc
        if not isinstance(body, dict):
            raise ValueError("EXA response must be a JSON object")
        request_id = str(body.get("requestId") or body.get("request_id") or "")
        search_type = str(body.get("searchType") or body.get("search_type") or "")
        raw_results = body.get("results", [])
        if not isinstance(raw_results, list):
            raise ValueError("EXA results must be a list")

        rejection_counts: dict[str, int] = {}

        def reject(reason: str) -> None:
            rejection_counts[reason] = rejection_counts.get(reason, 0) + 1

        normalized: list[ExaResult] = []
        for item in raw_results:
            if not isinstance(item, dict):
                reject("malformed_result")
                continue
            published = _utc_datetime(item.get("publishedDate"))
            if published is None:
                reject("missing_or_invalid_date")
                continue
            if published < args.start or published > args.end:
                reject("outside_date_window")
                continue
            url = str(item.get("url") or "").strip()
            host = _domain(url)
            if not host:
                reject("unsafe_url")
                continue
            if not _domain_allowed(host, args.include_domains):
                reject("outside_included_domains")
                continue
            if args.exclude_domains and _domain_allowed(host, args.exclude_domains):
                reject("excluded_domain")
                continue
            title = " ".join(str(item.get("title") or "").split())
            if not title:
                reject("missing_title")
                continue
            text = str(item.get("text") or "").strip()[: args.max_content_chars]
            raw_highlights = item.get("highlights") or []
            if isinstance(raw_highlights, str):
                raw_highlights = [raw_highlights]
            if not isinstance(raw_highlights, list):
                raw_highlights = []
            highlights = tuple(
                str(value).strip()[:2_000]
                for value in raw_highlights
                if str(value).strip()
            )
            summary = str(item.get("summary") or "").strip()[: args.max_content_chars]
            normalized.append(
                ExaResult(
                    result_id=str(item.get("id") or url),
                    title=title,
                    url=url,
                    published_at=published,
                    text=text,
                    highlights=highlights,
                    domain=host,
                    request_id=request_id,
                    summary=summary,
                )
            )

        result = ExaSearchResponse(
            results=tuple(normalized),
            request_id=request_id,
            search_type=search_type,
            cost_usd=_cost_total(body),
            cache_hit=False,
            raw_result_count=len(raw_results),
            rejection_counts=dict(sorted(rejection_counts.items())),
        )
        with self._lock:
            self._cache[args.cache_key] = (time.monotonic(), result)
        return result
