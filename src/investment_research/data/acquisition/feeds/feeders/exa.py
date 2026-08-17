"""Persistent, budget-aware EXA news feeder for narrative evidence only."""

from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, List

from investment_research.data.reference.aliases import CompanyAliasStore
from investment_research.data.evidence.domain_policy import DomainPolicy
from investment_research.data.evidence.planner import NewsQueryPlanner
from investment_research.data.evidence.store import (
    DEFAULT_NEWS_DB_PATH,
    NewsArticle,
    NewsBudgetLedger,
    NewsStore,
)
from investment_research.data.acquisition.web_search.exa import ExaSearchClient, ExaSearchResponse
from investment_research.data.acquisition.feeds.feeders.base import BaseFeeder
from investment_research.contracts.evidence import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
    contains_financial_keywords,
    is_substantive,
    looks_english,
)


logger = logging.getLogger(__name__)


def _enabled(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _disabled(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"0", "false", "no", "off"}


class ExaNewsFeeder(BaseFeeder):
    """Read-through EXA store with query checkpoints and a fail-closed budget."""

    source_name = "exa"

    def __init__(
        self,
        *,
        client: ExaSearchClient | None = None,
        enabled: bool | None = None,
        count: int = 10,
        include_domains: tuple[str, ...] = (),
        exclude_domains: tuple[str, ...] = (),
        db_path: str | Path = DEFAULT_NEWS_DB_PATH,
        store: NewsStore | None = None,
        alias_store: CompanyAliasStore | None = None,
        budget_ledger: NewsBudgetLedger | None = None,
        domain_policy: DomainPolicy | None = None,
        planner: NewsQueryPlanner | None = None,
        daily_budget_usd: Any = None,
    ) -> None:
        self.client = client or ExaSearchClient()
        configured_enabled = os.getenv("INVESTMENT_RESEARCH_ENABLE_EXA")
        self.explicitly_disabled = bool(enabled is False) or (
            enabled is None and configured_enabled is not None and _disabled(configured_enabled)
        )
        if enabled is not None:
            self.enabled = bool(enabled)
        elif configured_enabled is None or not configured_enabled.strip():
            # No explicit flag keeps the read-through cache active.  The API
            # key still gates remote calls through ``client.available``.
            self.enabled = True
        else:
            self.enabled = _enabled(configured_enabled)
        self.count = max(1, min(int(count), 10))
        configured_domains = tuple(
            value.strip().lower()
            for value in os.getenv("EXA_NEWS_INCLUDE_DOMAINS", "").split(",")
            if value.strip()
        )
        configured_exclusions = tuple(
            value.strip().lower()
            for value in os.getenv("EXA_NEWS_EXCLUDE_DOMAINS", "").split(",")
            if value.strip()
        )
        self.include_domains = include_domains or configured_domains
        self._initialization_error = ""
        try:
            self.domain_policy = domain_policy or DomainPolicy.load(
                os.getenv("EXA_NEWS_DOMAIN_POLICY") or None
            )
            self.exclude_domains = tuple(
                dict.fromkeys((*exclude_domains, *configured_exclusions, *self.domain_policy.blocked))
            )
            resolved_path = store.path if store is not None else db_path
            self.store = store or NewsStore(resolved_path)
            self.alias_store = alias_store or CompanyAliasStore(self.store.path)
            self.budget_ledger = budget_ledger or NewsBudgetLedger(
                self.store.path,
                daily_budget_usd=daily_budget_usd,
            )
        except Exception as exc:
            self._initialization_error = f"{type(exc).__name__}: {exc}"
            self.domain_policy = domain_policy or DomainPolicy.default()
            self.exclude_domains = tuple(dict.fromkeys((*exclude_domains, *configured_exclusions)))
            self.store = store
            self.alias_store = alias_store
            self.budget_ledger = budget_ledger
        configured_mode = str(os.getenv("EXA_NEWS_QUERY_MODE", "query_pack")).strip().lower()
        self.planner = planner or NewsQueryPlanner(legacy_mode=configured_mode == "legacy")
        # Opt-in: request Exa's abstractive, query-tailored summary per article.
        # Off by default because summaries add per-result LLM cost at Exa's side.
        self.include_summary = _enabled(os.getenv("EXA_NEWS_INCLUDE_SUMMARY"))

    def is_available(self) -> bool:
        return (
            not self.explicitly_disabled
            and self.enabled
            and self.client.available
            and not self._initialization_error
        )

    def unavailable_reason(self) -> str:
        if self.explicitly_disabled or not self.enabled:
            return "INVESTMENT_RESEARCH_ENABLE_EXA explicitly disables EXA"
        if self._initialization_error:
            return f"EXA news store initialization failed: {self._initialization_error}"
        if not self.client.available:
            return "EXA_API_KEY is missing or is a placeholder"
        return "unknown EXA configuration error"

    @staticmethod
    def _signals(records: list[NewsArticle]) -> list[IngestedSignal]:
        return [
            IngestedSignal(
                source_id=record.url_hash,
                source_name="exa",
                content_type=ContentType.NEWS_SHORT,
                tickers=[record.ticker],
                published_at=record.published_at,
                ingested_at=record.first_seen_at,
                canonical_url=record.canonical_url,
                title=record.title,
                body=record.body or "\n".join(record.highlights) or f"See source: {record.canonical_url}",
                speaker_name=record.domain,
                speaker_role=None,
                salience=record.salience,
                source_credibility=record.credibility,
                raw_engagement={
                    "headline_match": 1.0 if record.salience >= 1.0 else 0.0,
                },
                is_ticker_resolved=True,
                is_english=record.is_english,
                is_substantive=record.is_substantive,
                author_is_low_trust=False,
                contains_financial_keywords=record.contains_financial_keywords,
            )
            for record in records
        ]

    def _read_stored(self, ticker: str, start: datetime, end: datetime, known_by: datetime) -> list[NewsArticle]:
        if self.store is None:
            return []
        return self.store.read_articles(ticker, start=start, end=end, known_by=known_by)

    def _set_rich_status(
        self,
        status: str,
        *,
        ticker: str = "",
        records: list[NewsArticle],
        reason: str,
        remote_calls: int,
        accepted: int,
        new: int,
        now: datetime,
    ) -> None:
        budget = self.budget_ledger.status(now=now) if self.budget_ledger is not None else {}
        kpi_ticker = ticker or (records[0].ticker if records else None)
        kpis = self.store.fetch_kpis(ticker=kpi_ticker, utc_day=now.date()) if self.store else {}
        self.last_fetch_status = {
            "status": status,
            "count": len(records),
            "reason": " ".join(str(reason or "").split())[:500],
            "remote_call_count": int(remote_calls),
            "accepted_articles": int(accepted),
            "new_articles": int(new),
            "utc_day_cost_usd": budget.get("cost_usd"),
            "utc_day_budget_usd": budget.get("budget_usd"),
            "kpis": kpis,
        }

    def _fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        if self.store is None or self.alias_store is None or self.budget_ledger is None:
            raise RuntimeError(self._initialization_error or "EXA persistence is unavailable")

        ticker = request.ticker.upper()
        now = request.window_end
        start = request.window_start
        company = self.alias_store.resolve(ticker)
        records = self._read_stored(ticker, start, now, now)
        operational_now = datetime.now(timezone.utc)
        if now.date() < operational_now.date():
            self._set_rich_status(
                "cached",
                ticker=ticker,
                records=records,
                reason=(
                    "historical point-in-time request; remote retrieval disabled "
                    "and only evidence known by the as-of boundary was returned"
                ),
                remote_calls=0,
                accepted=0,
                new=0,
                now=operational_now,
            )
            return self._signals(records)

        if not self.client.available:
            self._set_rich_status(
                "disabled",
                ticker=ticker,
                records=records,
                reason="EXA_API_KEY is missing or is a placeholder; returned cached evidence",
                remote_calls=0,
                accepted=0,
                new=0,
                now=now,
            )
            return self._signals(records)
        if self.budget_ledger.daily_budget_usd is None:
            self._set_rich_status(
                "disabled",
                ticker=ticker,
                records=records,
                reason=self.budget_ledger.configuration_error,
                remote_calls=0,
                accepted=0,
                new=0,
                now=now,
            )
            return self._signals(records)

        remote_calls = 0
        accepted_total = 0
        new_total = 0
        terminal_status = ""
        terminal_reason = ""

        for spec in self.planner.plan(company, now):
            window = self.store.next_query_window(
                ticker=ticker,
                query_class=spec.query_class,
                query_version=spec.query_version,
                requested_start=start,
                requested_end=now,
                now=now,
            )
            if window is None:
                continue
            window_start, window_end = window
            search_kwargs = {
                "start_published_date": window_start,
                "end_published_date": window_end,
                "include_domains": self.include_domains,
                "exclude_domains": self.exclude_domains,
                "num_results": self.count,
                "category": "news",
                "max_content_chars": 4_000,
                "include_text": spec.include_text,
                "user_location": spec.user_location,
            }
            if self.include_summary:
                # Tailor the abstractive summary to what this ticker's readers need.
                search_kwargs["summary_query"] = (
                    f"Summarize the key facts about {company.canonical_name or company.ticker} "
                    "in one or two sentences for an investor."
                )
            cached_response = self.client.get_cached_response(spec.query, **search_kwargs)
            reservation = None
            if cached_response is None:
                reservation = self.budget_ledger.reserve(
                    ticker=ticker,
                    query_class=spec.query_class,
                    now=now,
                )
                if reservation is None:
                    terminal_status = "budget-exhausted"
                    budget_status = self.budget_ledger.status(now=now)
                    terminal_reason = (
                        "EXA daily budget exhausted before eligible query; returned cached evidence "
                        f"(cost={budget_status.get('cost_usd')}, budget={budget_status.get('budget_usd')})"
                    )
                    break

            started = time.monotonic()
            try:
                response: ExaSearchResponse = cached_response or self.client.search_with_metadata(
                    spec.query,
                    **search_kwargs,
                )
            except Exception as exc:
                duration_ms = (time.monotonic() - started) * 1_000.0
                error = f"{type(exc).__name__}: {exc}"
                if reservation is not None:
                    self.budget_ledger.retain_after_error(reservation, error=error, now=now)
                    remote_calls += 1
                self.store.record_checkpoint(
                    ticker=ticker,
                    query_class=spec.query_class,
                    query_version=spec.query_version,
                    window_start=window_start,
                    window_end=window_end,
                    attempted_at=now,
                    success=False,
                    error=error,
                )
                self.store.record_fetch(
                    attempted_at=now,
                    ticker=ticker,
                    query_class=spec.query_class,
                    query_version=spec.query_version,
                    window_start=window_start,
                    window_end=window_end,
                    duration_ms=duration_ms,
                    status="error",
                    error=error,
                )
                terminal_status = "error"
                terminal_reason = error
                break

            duration_ms = (time.monotonic() - started) * 1_000.0
            effective_cache_hit = bool(response.cache_hit or cached_response is not None)
            pricing_drift = False
            pricing_warning = ""
            if reservation is not None:
                if not effective_cache_hit:
                    remote_calls += 1
                settlement = self.budget_ledger.settle(
                    reservation,
                    0.0 if effective_cache_hit else response.cost_usd,
                    now=now,
                )
                pricing_drift = bool(settlement["pricing_drift"])
                pricing_warning = str(settlement["warning"] or "")

            discard_reasons = dict(response.rejection_counts)
            accepted = 0
            new_count = 0
            for result in response.results:
                if self.domain_policy.is_blocked(result.domain):
                    discard_reasons["blocked_domain"] = discard_reasons.get("blocked_domain", 0) + 1
                    continue
                body = result.text or "\n".join(result.highlights)
                blob = f"{result.title} {body}"
                financial = contains_financial_keywords(blob)
                entity_match = self.alias_store.match_entity(
                    company,
                    blob,
                    contains_financial_keywords=financial,
                )
                if not entity_match.matched:
                    discard_reasons["entity_mismatch"] = discard_reasons.get("entity_mismatch", 0) + 1
                    continue
                headline_match = self.alias_store.match_entity(
                    company,
                    result.title,
                    contains_financial_keywords=financial,
                ).matched
                _, is_new = self.store.upsert_article(
                    url=result.url,
                    domain=result.domain,
                    title=result.title,
                    body=body,
                    highlights=result.highlights,
                    published_at=result.published_at,
                    ticker=ticker,
                    matched_alias=entity_match.alias,
                    query_class=spec.query_class,
                    credibility=self.domain_policy.credibility(result.domain),
                    salience=1.0 if headline_match else 0.7,
                    is_english=looks_english(blob),
                    is_substantive=is_substantive(body),
                    contains_financial_keywords=financial,
                    entity_distinctiveness=entity_match.distinctiveness,
                    provider_name="exa",
                    provider_id=result.result_id,
                    provider_metadata={
                        "request_id": response.request_id,
                        "search_type": response.search_type,
                        **({"summary": result.summary} if result.summary else {}),
                    },
                    seen_at=now,
                )
                accepted += 1
                new_count += int(is_new)

            self.store.record_fetch(
                attempted_at=now,
                ticker=ticker,
                query_class=spec.query_class,
                query_version=spec.query_version,
                window_start=window_start,
                window_end=window_end,
                request_id=response.request_id,
                returned_count=response.raw_result_count,
                accepted_count=accepted,
                new_count=new_count,
                discard_reasons=discard_reasons,
                cost_usd=0.0 if effective_cache_hit else response.cost_usd,
                cache_hit=effective_cache_hit,
                duration_ms=duration_ms,
                status="success",
            )
            self.store.record_checkpoint(
                ticker=ticker,
                query_class=spec.query_class,
                query_version=spec.query_version,
                window_start=window_start,
                window_end=window_end,
                attempted_at=now,
                success=True,
            )
            accepted_total += accepted
            new_total += new_count
            if pricing_drift:
                logger.warning("EXA pricing drift for %s: %s", ticker, pricing_warning)
                terminal_reason = pricing_warning
                break

        records = self._read_stored(ticker, start, now, now)
        if not terminal_status:
            if remote_calls:
                terminal_status = "loaded" if records else "empty"
            elif records:
                terminal_status = "cached"
            else:
                terminal_status = "empty"
        self._set_rich_status(
            terminal_status,
            ticker=ticker,
            records=records,
            reason=terminal_reason,
            remote_calls=remote_calls,
            accepted=accepted_total,
            new=new_total,
            now=now,
        )
        return self._signals(records)

    def safe_fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        """Return cache on remote unavailability while preserving precise status."""

        if self.explicitly_disabled or not self.enabled:
            self._set_rich_status(
                "disabled",
                records=[],
                reason="INVESTMENT_RESEARCH_ENABLE_EXA explicitly disables EXA",
                remote_calls=0,
                accepted=0,
                new=0,
                now=datetime.now(timezone.utc),
            )
            return []
        if self._initialization_error:
            self._set_fetch_status("error", reason=self.unavailable_reason())
            return []
        try:
            payloads = self._fetch(request)
            logger.info(
                "%s: returned %d signals for %s (%s).",
                self.source_name,
                len(payloads),
                request.ticker,
                self.last_fetch_status.get("status"),
            )
            return payloads
        except Exception as exc:
            logger.error("EXA read-through fetch failed for %s: %s", request.ticker, exc, exc_info=True)
            self._set_fetch_status("error", reason=f"{type(exc).__name__}: {exc}")
            return []
