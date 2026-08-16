"""Shared request-scoped concerns for the HTTP layer.

Currently one: the screener rate limit. It is a fixed-window counter held in
process memory, which is the right shape for the single-process local
deployment this app targets — a shared store would be required only once more
than one worker serves the same client, and pretending otherwise would give a
false sense of a limit that is not actually enforced.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

SCREENER_RATE_LIMIT = 120
SCREENER_RATE_WINDOW_SECONDS = 60

_SCREENER_RATE_LOCK = threading.Lock()
_SCREENER_REQUESTS: dict[str, deque[float]] = defaultdict(deque)


def enforce_screener_rate_limit(
    request: Request,
    *,
    limit: int = SCREENER_RATE_LIMIT,
    window_seconds: int = SCREENER_RATE_WINDOW_SECONDS,
) -> None:
    """Raise 429 once a client exceeds the screener request budget."""

    client = request.client.host if request.client else "local"
    now = time.monotonic()
    with _SCREENER_RATE_LOCK:
        bucket = _SCREENER_REQUESTS[client]
        while bucket and now - bucket[0] >= window_seconds:
            bucket.popleft()
        if len(bucket) >= limit:
            raise HTTPException(status_code=429, detail="Screener request rate limit exceeded.")
        bucket.append(now)
