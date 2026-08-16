"""
Tier 2 — Local LLM deep inference with FinBERT prior injection.

Architecture §1.4: The compiled context line becomes
    [0] [finbert=NEG 0.81 | cred=0.85 | salience=0.74] (alpaca) "headline" :: snippet
so the model calibrates against the cheap classifier rather than re-deriving polarity blind.

Each returned driver must cite the INDEX(ES) of the source lines it relied on.
Drivers with no valid evidence index are discarded before the result is returned —
this is the anti-hallucination hook that makes Phase 3 narrative non-fabricated.

Two public entry points:
  run_tier2_scoring       — news/social modality → Tier2Result
  run_qa_evasion_check    — Tier T2 transcript escalation → List[EvasionVerdict]

Both degrade gracefully when Ollama is unavailable or times out.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import requests
import requests.exceptions

from investment_research.platform.paths import CACHE_ROOT
from investment_research.xmaf.state_machine.nodes.sentiment_node.cascade.tier1_finbert import AnnotatedSignal
from investment_research.xmaf.state_machine.nodes.sentiment_node.config import (
    LLM_API_KEY,
    TIER2_LLM_MODEL,
    TIER2_LLM_URL,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.transcripts.segmenter import QAPair

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Runtime constants (env-overridable)
# ---------------------------------------------------------------------------

_SCORE_TIMEOUT: float = float(os.getenv("TIER2_SCORE_TIMEOUT", "60.0"))
_EVASION_TIMEOUT: float = float(os.getenv("TIER2_EVASION_TIMEOUT", "30.0"))
_CONNECT_TIMEOUT: float = float(os.getenv("TIER2_CONNECT_TIMEOUT", "3.0"))
_LLM_SEED: int = int(os.getenv("TIER2_LLM_SEED", "17"))
_LLM_TEMPERATURE: float = 0.0
_LLM_TOP_K: int = 1
_LLM_TOP_P: float = 1.0
_LLM_NUM_CTX: int = int(os.getenv("TIER2_LLM_NUM_CTX", "8192"))
_VERDICT_CACHE_PATH = Path(
    os.getenv("TIER2_VERDICT_CACHE_PATH", str(CACHE_ROOT / "tier2_verdicts.sqlite"))
).expanduser()

_IS_OLLAMA: bool = "localhost:11434" in TIER2_LLM_URL


def _cache_key(prompt: str) -> str:
    payload = json.dumps(
        {
            "model": TIER2_LLM_MODEL,
            "prompt": prompt,
            "temperature": _LLM_TEMPERATURE,
            "seed": _LLM_SEED,
            "top_k": _LLM_TOP_K,
            "top_p": _LLM_TOP_P,
            "num_ctx": _LLM_NUM_CTX,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _cached_verdict(key: str) -> str | None:
    if not _VERDICT_CACHE_PATH.exists():
        return None
    try:
        with sqlite3.connect(_VERDICT_CACHE_PATH, timeout=5) as connection:
            connection.execute("PRAGMA busy_timeout = 5000")
            row = connection.execute(
                "SELECT response FROM verdict_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            return str(row[0]) if row else None
    except sqlite3.Error:
        return None


def _store_verdict(key: str, response: str) -> None:
    try:
        _VERDICT_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(_VERDICT_CACHE_PATH, timeout=5) as connection:
            connection.execute("PRAGMA busy_timeout = 5000")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS verdict_cache (
                    cache_key TEXT PRIMARY KEY,
                    response TEXT NOT NULL,
                    model TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                INSERT INTO verdict_cache(cache_key, response, model)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET response = excluded.response
                """,
                (key, response, TIER2_LLM_MODEL),
            )
    except sqlite3.Error as exc:
        logger.warning("Tier 2 verdict cache write failed: %s", exc)

# ---------------------------------------------------------------------------
# Prompt loading — resolve relative to this file at import time
# ---------------------------------------------------------------------------

_PROMPTS_DIR: Path = Path(__file__).resolve().parent.parent / "prompts"


def _load_prompt(filename: str) -> str:
    path = _PROMPTS_DIR / filename
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.error("Prompt template missing: %s (%s)", path, exc)
        return ""


_SCORE_TEMPLATE: str = _load_prompt("sentiment_score.txt")
_EVASION_TEMPLATE: str = _load_prompt("qa_evasion.txt")

# ---------------------------------------------------------------------------
# Output types
# ---------------------------------------------------------------------------


@dataclass
class Tier2Driver:
    """One LLM-identified sentiment driver with grounded source evidence."""

    claim: str
    polarity: Literal["bullish", "bearish", "neutral"]
    evidence_idx: List[int] = field(default_factory=list)
    """Indices into the :class:`AnnotatedSignal` list passed to :func:`run_tier2_scoring`."""


@dataclass
class Tier2Result:
    """Per-modality result of :func:`run_tier2_scoring`."""

    score: float = 0.0
    """Aggregate sentiment ∈ [−1, 1]."""

    confidence: float = 0.0
    """LLM self-reported confidence ∈ [0, 1]."""

    key_drivers: List[Tier2Driver] = field(default_factory=list)
    """Validated drivers (evidence_idx checked against source_count)."""

    source_count: int = 0
    """Number of :class:`AnnotatedSignal` lines that formed the context."""

    degraded: bool = False
    """True when the LLM was unavailable; score and confidence are 0.0."""


@dataclass
class EvasionVerdict:
    """Tier T2 confirmation for one Q&A pair."""

    pair_index: int
    """0-based index into the input list passed to :func:`run_qa_evasion_check`."""

    is_evasive: bool = False
    """True when the LLM confirms the executive evaded the question."""

    reason: str = ""
    """One-sentence explanation from the LLM."""

    degraded: bool = False
    """True when the LLM was unavailable; is_evasive defaults to False (conservative)."""


# ---------------------------------------------------------------------------
# Neutral fallback factories
# ---------------------------------------------------------------------------


def _neutral_score(source_count: int = 0) -> Tier2Result:
    return Tier2Result(
        score=0.0, confidence=0.0, key_drivers=[], source_count=source_count, degraded=True
    )


def _neutral_verdict(pair_index: int) -> EvasionVerdict:
    return EvasionVerdict(
        pair_index=pair_index,
        is_evasive=False,
        reason="degraded — LLM unavailable or timed out",
        degraded=True,
    )


# ---------------------------------------------------------------------------
# LLM call — handles Ollama and OpenAI-compat endpoints
# ---------------------------------------------------------------------------


def _call_llm(prompt: str, timeout: float) -> Optional[str]:
    """POST to the configured LLM endpoint; return raw response text or None.

    Timeout is ``(_CONNECT_TIMEOUT, timeout)`` — the connect phase fails fast
    (3 s) if Ollama is not running; the read phase is given ``timeout`` seconds.
    Any network error or non-200 status returns None and logs a WARNING so the
    caller can use its neutral fallback without raising.
    """
    key = _cache_key(prompt)
    cached = _cached_verdict(key)
    if cached is not None:
        return cached

    try:
        if _IS_OLLAMA:
            payload: Dict[str, Any] = {
                "model": TIER2_LLM_MODEL,
                "prompt": prompt,
                "stream": False,
                "format": "json",
                "options": {
                    "temperature": _LLM_TEMPERATURE,
                    "seed": _LLM_SEED,
                    "top_k": _LLM_TOP_K,
                    "top_p": _LLM_TOP_P,
                    "num_ctx": _LLM_NUM_CTX,
                },
            }
            resp = requests.post(
                TIER2_LLM_URL,
                json=payload,
                timeout=(_CONNECT_TIMEOUT, timeout),
            )
            if resp.status_code == 404:
                err = resp.json().get("error", "unknown 404")
                logger.warning(
                    "Ollama 404: %s — model '%s' may not be pulled (run: ollama pull %s).",
                    err,
                    TIER2_LLM_MODEL,
                    TIER2_LLM_MODEL,
                )
                return None
            resp.raise_for_status()
            response_text = resp.json().get("response", "")
            if response_text:
                _store_verdict(key, response_text)
            return response_text

        else:
            headers = {
                "Authorization": f"Bearer {LLM_API_KEY}",
                "Content-Type": "application/json",
            }
            payload = {
                "model": TIER2_LLM_MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
                "temperature": _LLM_TEMPERATURE,
                "top_p": _LLM_TOP_P,
                "seed": _LLM_SEED,
            }
            resp = requests.post(
                TIER2_LLM_URL,
                json=payload,
                headers=headers,
                timeout=(_CONNECT_TIMEOUT, timeout),
            )
            resp.raise_for_status()
            response_text = resp.json()["choices"][0]["message"]["content"]
            if response_text:
                _store_verdict(key, response_text)
            return response_text

    except requests.exceptions.Timeout:
        logger.warning(
            "Tier 2 LLM timed out (connect=%.1fs read=%.1fs) — returning neutral.",
            _CONNECT_TIMEOUT,
            timeout,
        )
        return None
    except requests.exceptions.ConnectionError:
        logger.warning(
            "Tier 2 LLM connection refused at %s — Ollama may not be running. "
            "Returning neutral.",
            TIER2_LLM_URL,
        )
        return None
    except Exception as exc:
        logger.warning("Tier 2 LLM call failed (%s) — returning neutral.", exc)
        return None


# ---------------------------------------------------------------------------
# JSON parsing
# ---------------------------------------------------------------------------


def _parse_json(raw: str) -> Optional[Dict[str, Any]]:
    """Strip markdown fences and parse. Returns None on decode failure."""
    text = raw.strip()
    if text.startswith("```json"):
        text = text[7:]
    elif text.startswith("```"):
        text = text[3:]
    if text.endswith("```"):
        text = text[:-3]
    text = text.strip()

    # Skip any preamble before the first '{'
    brace = text.find("{")
    if brace > 0:
        text = text[brace:]

    try:
        result = json.loads(text)
        if not isinstance(result, dict):
            logger.warning("LLM returned JSON but not an object: %r", text[:100])
            return None
        return result
    except json.JSONDecodeError:
        logger.warning("JSON decode failed on LLM response: %.200s", raw)
        return None


# ---------------------------------------------------------------------------
# Evidence index validation
# ---------------------------------------------------------------------------


def _validate_drivers(raw: Any, source_count: int) -> List[Tier2Driver]:
    """Parse the raw ``key_drivers`` list from the LLM and validate evidence indices.

    A driver whose ``evidence_idx`` contains no integers in ``[0, source_count)``
    is silently discarded.  This is the deterministic anti-hallucination gate:
    if the model cannot point to a real source line it should not have claimed it.
    """
    if not isinstance(raw, list):
        return []

    drivers: List[Tier2Driver] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        claim = str(item.get("claim", "")).strip()
        if not claim:
            continue
        polarity = str(item.get("polarity", "neutral")).lower()
        if polarity not in ("bullish", "bearish", "neutral"):
            polarity = "neutral"

        raw_idx = item.get("evidence_idx", [])
        if not isinstance(raw_idx, list):
            raw_idx = []
        good_idx = [
            int(i)
            for i in raw_idx
            if isinstance(i, (int, float)) and 0 <= int(i) < source_count
        ]
        if not good_idx:
            logger.debug(
                "Driver discarded — no valid evidence_idx in [0, %d): %.60s",
                source_count,
                claim,
            )
            continue

        drivers.append(
            Tier2Driver(
                claim=claim,
                polarity=polarity,  # type: ignore[arg-type]
                evidence_idx=good_idx,
            )
        )

    return drivers


# ---------------------------------------------------------------------------
# Template substitution (avoids format() conflicts with JSON braces)
# ---------------------------------------------------------------------------


def _fill(template: str, slots: Dict[str, str]) -> str:
    result = template
    for key, value in slots.items():
        result = result.replace(f"{{{key}}}", value)
    return result


# ---------------------------------------------------------------------------
# Public API — scoring
# ---------------------------------------------------------------------------


def run_tier2_scoring(
    annotated: List[AnnotatedSignal],
    modality: Literal["news", "social"],
    ticker: str = "",
    timeout: float = _SCORE_TIMEOUT,
    allow_llm: bool = True,
) -> Tier2Result:
    """Run Ollama deep inference on a Tier 1 survivor set.

    Each :class:`AnnotatedSignal` is rendered as a numbered context line that
    embeds the FinBERT label and confidence as a prior.  The LLM is instructed
    to reference source indices in every driver it returns; drivers that cite
    no valid index are stripped before the result is handed back.

    Parameters
    ----------
    annotated:
        Tier 1 survivors for one modality (homogeneous: news **or** social).
    modality:
        Used in the prompt and in logging.
    ticker:
        Equity ticker for prompt context (e.g. ``"NVDA"``).
    timeout:
        Ollama read timeout in seconds; connect timeout is always 3 s.

    Returns
    -------
    Tier2Result
        ``degraded=True`` with score=0.0 when the LLM was unavailable.
    """
    if not annotated:
        return Tier2Result(source_count=0, degraded=False)

    source_count = len(annotated)
    if not allow_llm:
        return _neutral_score(source_count)

    if not _SCORE_TEMPLATE:
        logger.error("sentiment_score.txt missing — returning neutral Tier2Result.")
        return _neutral_score(source_count)

    context_lines = "\n".join(
        a.tier2_context_line(i) for i, a in enumerate(annotated)
    )
    prompt = _fill(_SCORE_TEMPLATE, {
        "ticker":        ticker or "UNKNOWN",
        "modality":      modality,
        "n_sources":     str(source_count),
        "context_lines": context_lines,
    })

    raw = _call_llm(prompt, timeout)
    if raw is None:
        return _neutral_score(source_count)

    data = _parse_json(raw)
    if data is None:
        return _neutral_score(source_count)

    try:
        score = max(-1.0, min(1.0, float(data.get("score", 0.0))))
        confidence = max(0.0, min(1.0, float(data.get("confidence", 0.0))))
        drivers = _validate_drivers(data.get("key_drivers", []), source_count)
    except (TypeError, ValueError) as exc:
        logger.warning("Tier 2 result field parse error (%s) — returning neutral.", exc)
        return _neutral_score(source_count)

    logger.info(
        "Tier 2 [%s/%s]: score=%.3f conf=%.3f valid_drivers=%d/%d",
        ticker or "—",
        modality,
        score,
        confidence,
        len(drivers),
        len(data.get("key_drivers", [])),
    )
    return Tier2Result(
        score=score,
        confidence=confidence,
        key_drivers=drivers,
        source_count=source_count,
        degraded=False,
    )


# ---------------------------------------------------------------------------
# Public API — Q&A evasion check (Tier T2 transcript side-channel)
# ---------------------------------------------------------------------------


def run_qa_evasion_check(
    qa_pairs: List[QAPair],
    timeout: float = _EVASION_TIMEOUT,
    allow_llm: bool = True,
) -> List[EvasionVerdict]:
    """LLM-confirm evasion on Q&A pairs pre-filtered by DS ≥ τ_ds.

    The caller is responsible for threshold filtering (only escalate pairs where
    DS ≥ ``DS_ESCALATION_THRESHOLD``).  A pair that the LLM judges substantive —
    even if ARD was high — is NOT marked evasive: this guards against ARD false
    positives from legitimately reframed executive answers.

    Runs sequentially, one LLM call per pair.  Wall time is bounded by
    ``timeout × len(qa_pairs)``.  On timeout or connection error, the pair
    receives a degraded verdict with ``is_evasive=False`` (conservative default).

    Parameters
    ----------
    qa_pairs:
        Pre-escalated Q&A pairs (DS gate already applied by caller).
    timeout:
        Per-pair Ollama read timeout in seconds.

    Returns
    -------
    List[EvasionVerdict]
        One verdict per input pair, in the same order.
    """
    if not qa_pairs:
        return []
    if not allow_llm:
        return [_neutral_verdict(i) for i in range(len(qa_pairs))]

    if not _EVASION_TEMPLATE:
        logger.error("qa_evasion.txt missing — returning neutral verdicts.")
        return [_neutral_verdict(i) for i in range(len(qa_pairs))]

    verdicts: List[EvasionVerdict] = []

    for idx, pair in enumerate(qa_pairs):
        prompt = _fill(_EVASION_TEMPLATE, {
            "question_text": pair.question.text,
            "answer_text":   pair.answer.text,
            "speaker_name":  pair.answer.speaker_name or "Executive",
            "speaker_role":  pair.answer.speaker_role or "Unknown",
        })

        raw = _call_llm(prompt, timeout)
        if raw is None:
            verdicts.append(_neutral_verdict(idx))
            continue

        data = _parse_json(raw)
        if data is None:
            verdicts.append(_neutral_verdict(idx))
            continue

        try:
            is_evasive = bool(data.get("is_evasive", False))
            reason = str(data.get("reason", "")).strip()
        except (TypeError, ValueError):
            verdicts.append(_neutral_verdict(idx))
            continue

        logger.debug(
            "Evasion[%d] %s (%s): evasive=%s — %s",
            idx,
            pair.answer.speaker_name or "?",
            pair.answer.speaker_role or "?",
            is_evasive,
            reason[:80],
        )
        verdicts.append(
            EvasionVerdict(
                pair_index=idx,
                is_evasive=is_evasive,
                reason=reason,
                degraded=False,
            )
        )

    evasive = sum(1 for v in verdicts if v.is_evasive and not v.degraded)
    degraded = sum(1 for v in verdicts if v.degraded)
    logger.info(
        "Evasion check: %d/%d pairs confirmed evasive (degraded=%d).",
        evasive, len(qa_pairs), degraded,
    )
    return verdicts
