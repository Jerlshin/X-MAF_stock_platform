import logging
import math
import os
import time
from datetime import datetime, timedelta, timezone
from typing import List

from investment_research.contracts.evidence import (
    ContentType,
    IngestedSignal,
    IngestionRequest,
    contains_financial_keywords,
    is_substantive,
    looks_english,
    ticker_is_mentioned,
)
from .base import BaseFeeder

logger = logging.getLogger(__name__)

try:
    import praw
    _PRAW_AVAILABLE = True
except ImportError:
    _PRAW_AVAILABLE = False
    logger.warning("praw not installed — Reddit ingestion disabled.")


class RedditSocialFeeder(BaseFeeder):
    """Fetches sentiment-relevant posts from financial subreddits via PRAW (OAuth)."""

    source_name = "reddit"
    SUBREDDITS = ("wallstreetbets", "stocks", "investing")

    # Reddit's search API has implicit ~7-day freshness regardless of our window.
    _MAX_LOOKBACK_DAYS = 7
    _RATE_LIMIT_DELAY = 0.6  # seconds between subreddit queries (free-tier ~60 rpm safe)

    # Salience normalizer: ln(score+1)*ratio. A ~22k-upvote post (ln≈10) maps to 1.0.
    _SALIENCE_NORM = 10.0

    # Author-trust thresholds.
    _MIN_AUTHOR_AGE_DAYS = 30
    _MIN_AUTHOR_KARMA = 100

    # Source-level trust prior for crowd-sourced social text.
    _CREDIBILITY = 0.40

    def __init__(self, posts_per_sub: int = 10) -> None:
        self.posts_per_sub = posts_per_sub
        self._reddit = None

        if not _PRAW_AVAILABLE:
            return

        client_id = os.getenv("REDDIT_CLIENT_ID", "")
        if not client_id or "YOUR_" in client_id:
            logger.info("REDDIT_CLIENT_ID not set / placeholder — Reddit ingestion will be skipped.")
            return

        try:
            self._reddit = praw.Reddit(
                client_id=client_id,
                client_secret=os.getenv("REDDIT_CLIENT_SECRET", ""),
                username=os.getenv("REDDIT_USERNAME", ""),
                password=os.getenv("REDDIT_PASSWORD", ""),
                # `.env.example` has documented REDDIT_USER_AGENT since before
                # the restructure, but nothing read it — the value was hardcoded
                # here. The literal default is kept unchanged so no deployment's
                # outward identity shifts without someone choosing it; it still
                # carries the name of the absorbed X-MAF project, which is the
                # last surviving instance of that name outside the docs.
                user_agent=os.getenv("REDDIT_USER_AGENT", "XMAF-IngestionBot/1.0"),
            )
            self._reddit.read_only = True
            logger.info("RedditSocialFeeder: PRAW client initialized.")
        except Exception as exc:
            logger.error("PRAW authentication failed: %s", exc)
            self._reddit = None

    def is_available(self) -> bool:
        return self._reddit is not None

    def _fetch(self, request: IngestionRequest) -> List[IngestedSignal]:
        ticker = request.ticker.upper()
        effective_days = min(request.lookback_days, self._MAX_LOOKBACK_DAYS)
        cutoff = request.window_end - timedelta(days=effective_days)
        search_symbol = ticker.removesuffix(".NS").removesuffix(".BO")
        query = f"${search_symbol}" if len(search_symbol) <= 5 else search_symbol

        signals: List[IngestedSignal] = []
        for sub_name in self.SUBREDDITS:
            try:
                results = self._reddit.subreddit(sub_name).search(
                    query=query, sort="hot", time_filter="week", limit=self.posts_per_sub
                )
                for post in results:
                    sig = self._build_signal(post, sub_name, ticker, cutoff, request.window_end)
                    if sig is not None:
                        signals.append(sig)
                time.sleep(self._RATE_LIMIT_DELAY)
            except Exception as exc:
                # Per-subreddit isolation: one failure never sinks the batch.
                logger.error("Reddit fetch failed for r/%s: %s", sub_name, exc)

        return signals

    def _build_signal(
        self,
        post,
        sub_name: str,
        ticker: str,
        cutoff: datetime,
        window_end: datetime,
    ):
        post_dt = datetime.fromtimestamp(post.created_utc, tz=timezone.utc)
        if post_dt < cutoff or post_dt > window_end:
            return None

        title = post.title or ""
        body = (post.selftext or "").strip()
        if not body or body in {"[removed]", "[deleted]"}:
            body = f"[Link post] {post.url}"

        # --- Group A: Social Engagement Weight -> salience ---------------------
        score = int(getattr(post, "score", 0) or 0)
        upvote_ratio = float(getattr(post, "upvote_ratio", 0.0) or 0.0)
        num_comments = int(getattr(post, "num_comments", 0) or 0)

        # Engagement Weight = ln(score + 1) * upvote_ratio  (guarded for negatives)
        engagement_weight = math.log(max(score, 0) + 1) * max(0.0, min(upvote_ratio, 1.0))
        salience = min(1.0, engagement_weight / self._SALIENCE_NORM)

        # --- Author trust -------------------------------------------------------
        author_is_low_trust, author_karma, author_age_days = self._assess_author(
            post.author,
            as_of=window_end,
        )

        blob = f"{title} {body}"
        permalink = getattr(post, "permalink", "") or ""
        url = f"https://www.reddit.com{permalink}" if permalink else (post.url or "https://www.reddit.com")

        return IngestedSignal(
            source_id=f"reddit_{post.id}",
            source_name=self.source_name,
            content_type=ContentType.SOCIAL_POST,
            tickers=[ticker],
            published_at=post_dt,
            canonical_url=url,
            title=f"[r/{sub_name}] {title}",
            body=body[:3000],
            speaker_name=str(post.author) if post.author else "DeletedUser",
            speaker_role=None,
            salience=salience,
            source_credibility=self._CREDIBILITY,
            raw_engagement={
                "score": float(score),
                "upvote_ratio": upvote_ratio,
                "num_comments": float(num_comments),
                "engagement_weight": round(engagement_weight, 4),
                "author_karma": float(author_karma),
                "author_age_days": float(author_age_days),
            },
            is_ticker_resolved=ticker_is_mentioned(blob, ticker),
            is_english=looks_english(blob),
            is_substantive=is_substantive(body),
            author_is_low_trust=author_is_low_trust,
            contains_financial_keywords=contains_financial_keywords(blob),
        )

    def _assess_author(self, author, *, as_of: datetime):
        """Return (is_low_trust, combined_karma, age_days). Conservative on error:
        an unverifiable / deleted author is treated as low trust."""
        if author is None:
            return True, 0, 0
        try:
            karma = int(getattr(author, "comment_karma", 0) or 0) + int(getattr(author, "link_karma", 0) or 0)
            created = getattr(author, "created_utc", None)
            if created:
                age_days = (as_of - datetime.fromtimestamp(created, tz=timezone.utc)).days
            else:
                age_days = 0
            low_trust = age_days < self._MIN_AUTHOR_AGE_DAYS or karma < self._MIN_AUTHOR_KARMA
            return low_trust, karma, age_days
        except Exception:
            # Suspended/shadowbanned/deleted accounts raise on attribute access.
            return True, 0, 0
