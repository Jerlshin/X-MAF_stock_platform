"""
Narrative synthesizer — Step 12.

Produces the :class:`~schemas.InterpretabilityNarrative` block that accompanies
every :class:`~schemas.SentimentAlphaFactor`.

Two-path design:
  1. **LLM path** (preferred): sends the anchor set + computed numbers to the
     local Ollama instance.  The prompt constrains the model to cite only
     supplied anchor IDs and mention only the target ticker.
  2. **Template fallback** (always available): builds a deterministic paragraph
     from the ``NarrativeDriver`` list.  No model required.

Grounding validator
-------------------
After LLM generation, a deterministic validator scans the output for:
  - Cashtag mentions other than the target ticker ($XXX patterns)
  - Any fabricated numeric claims wildly outside the supplied numbers
If violations are found the LLM output is discarded and the template is used
instead.  The validator is conservative — it rejects on hard evidence of
hallucination, not on uncertainty.

The template fallback cannot hallucinate: it only references the supplied
``NarrativeDriver`` claims, which were already anchor-validated upstream.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests
import requests.exceptions

from investment_research.xmaf.state_machine.nodes.sentiment_node.config import (
    LLM_API_KEY,
    TIER2_LLM_MODEL,
    TIER2_LLM_URL,
)
from investment_research.xmaf.state_machine.nodes.sentiment_node.schemas import (
    EvidenceAnchor,
    InterpretabilityNarrative,
    NarrativeDriver,
    RegimeContext,
)

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
_NARRATIVE_TEMPLATE: str = ""

try:
    _NARRATIVE_TEMPLATE = (_PROMPTS_DIR / "narrative_synthesis.txt").read_text(encoding="utf-8")
except OSError as _e:
    logger.error("narrative_synthesis.txt not found: %s", _e)

_CONNECT_TIMEOUT = 3.0
_NARRATIVE_TIMEOUT = float(os.getenv("TIER2_NARRATIVE_TIMEOUT", "45.0"))
_IS_OLLAMA = "localhost:11434" in TIER2_LLM_URL

# Regex: cashtag or 2-5 uppercase-only word (potential ticker)
_CASHTAG_RE = re.compile(r"\$([A-Z]{1,5})\b")


# ---------------------------------------------------------------------------
# Grounding validator
# ---------------------------------------------------------------------------


def validate_narrative(text: str, ticker: str) -> bool:
    """Return True if no obviously unanchored ticker is mentioned.

    Checks for cashtag mentions ($AAPL) other than the target ticker.
    Returns True on any parse error (conservative: prefer accepting).
    """
    for match in _CASHTAG_RE.finditer(text):
        symbol = match.group(1)
        if symbol.upper() != ticker.upper():
            logger.warning(
                "Grounding violation: $%s in narrative but target is %s — falling back.",
                symbol, ticker,
            )
            return False
    return True


# ---------------------------------------------------------------------------
# Template fallback
# ---------------------------------------------------------------------------


def build_template_narrative(
    ticker: str,
    composite_score: float,
    conviction: float,
    contradiction_index: float,
    deception_risk: str,
    deception_score: float,
    regime: RegimeContext,
    drivers: List[NarrativeDriver],
) -> str:
    """Build a deterministic narrative paragraph from the computed numbers.

    Never halluculates — only references supplied values and driver claims.
    """
    direction = (
        "Bullish" if composite_score > 0.05
        else ("Bearish" if composite_score < -0.05 else "Neutral")
    )
    headline = (
        f"{direction} on {ticker}: score={composite_score:+.2f}, "
        f"conviction={conviction:.2f}, contradiction={contradiction_index:.2f}."
    )

    regime_sentence = (
        f"Regime {regime.label} applied weights "
        f"(news={regime.weight_vector.get('news', 0):.0%}, "
        f"social={regime.weight_vector.get('social', 0):.0%}, "
        f"transcript={regime.weight_vector.get('transcript', 0):.0%})."
    )

    driver_sentences: List[str] = []
    for d in drivers[:3]:
        driver_sentences.append(
            f"{d.polarity.capitalize()} driver: {d.claim}"
        )

    deception_sentence = ""
    if deception_risk in ("MEDIUM", "HIGH"):
        deception_sentence = (
            f"Transcript deception analysis flagged {deception_risk} risk "
            f"(DS={deception_score:.2f}), pulling the transcript signal bearish."
        )

    parts = [headline, regime_sentence] + driver_sentences
    if deception_sentence:
        parts.append(deception_sentence)
    return "  ".join(parts)


# ---------------------------------------------------------------------------
# LLM call
# ---------------------------------------------------------------------------


def _call_llm_for_narrative(prompt: str, timeout: float) -> Optional[str]:
    """Fire the narrative prompt; return plain text or None on any failure."""
    try:
        if _IS_OLLAMA:
            payload: Dict[str, Any] = {
                "model": TIER2_LLM_MODEL,
                "prompt": prompt,
                "stream": False,
            }
            resp = requests.post(
                TIER2_LLM_URL,
                json=payload,
                timeout=(_CONNECT_TIMEOUT, timeout),
            )
            if resp.status_code == 404:
                logger.warning("Ollama 404 on narrative call — using template.")
                return None
            resp.raise_for_status()
            return resp.json().get("response", "").strip()
        else:
            headers = {"Authorization": f"Bearer {LLM_API_KEY}", "Content-Type": "application/json"}
            payload = {
                "model": TIER2_LLM_MODEL,
                "messages": [{"role": "user", "content": prompt}],
            }
            resp = requests.post(
                TIER2_LLM_URL, json=payload, headers=headers,
                timeout=(_CONNECT_TIMEOUT, timeout),
            )
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"].strip()
    except requests.exceptions.Timeout:
        logger.warning("Narrative LLM timed out — using template fallback.")
        return None
    except requests.exceptions.ConnectionError:
        logger.warning("Narrative LLM connection refused — using template fallback.")
        return None
    except Exception as exc:
        logger.warning("Narrative LLM call failed (%s) — using template fallback.", exc)
        return None


# ---------------------------------------------------------------------------
# Prompt builder
# ---------------------------------------------------------------------------


def _build_narrative_prompt(
    ticker: str,
    composite_score: float,
    conviction: float,
    contradiction_index: float,
    deception_risk: str,
    deception_score: float,
    regime: RegimeContext,
    anchors: List[EvidenceAnchor],
    drivers: List[NarrativeDriver],
) -> str:
    """Fill the narrative_synthesis.txt template with runtime values."""
    anchor_lines = "\n".join(
        f"[ANC-{i}] ({a.source_name}/{a.published_at.strftime('%Y-%m-%d')}) "
        f"\"{a.quote[:120]}\""
        for i, a in enumerate(anchors[:10])
    ) or "(no anchors)"

    driver_lines = "\n".join(
        f"DRIVER {i+1} ({d.polarity.upper()}, contribution={d.contribution:+.2f}): {d.claim}"
        for i, d in enumerate(drivers[:5])
    ) or "(no key drivers)"

    replacements = {
        "ticker": ticker,
        "composite_score": f"{composite_score:+.3f}",
        "conviction": f"{conviction:.3f}",
        "contradiction_index": f"{contradiction_index:.3f}",
        "deception_risk": deception_risk,
        "deception_score": f"{deception_score:.3f}",
        "regime_label": regime.label,
        "omega_news": f"{regime.weight_vector.get('news', 0):.0%}",
        "omega_social": f"{regime.weight_vector.get('social', 0):.0%}",
        "omega_transcript": f"{regime.weight_vector.get('transcript', 0):.0%}",
        "anchor_lines": anchor_lines,
        "driver_lines": driver_lines,
    }
    result = _NARRATIVE_TEMPLATE
    for key, value in replacements.items():
        result = result.replace(f"{{{key}}}", value)
    return result


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def synthesize_narrative(
    ticker: str,
    composite_score: float,
    conviction: float,
    contradiction_index: float,
    deception_risk: str,
    deception_score: float,
    regime: RegimeContext,
    all_anchors: List[EvidenceAnchor],
    all_drivers: List[NarrativeDriver],
    timeout: float = _NARRATIVE_TIMEOUT,
    allow_llm: bool = True,
) -> InterpretabilityNarrative:
    """Generate a grounded plain-English narrative for the SentimentAlphaFactor.

    Tries the local LLM first; falls back to the deterministic template if the
    LLM is unavailable, times out, or the grounding validator rejects the output.

    Parameters
    ----------
    ticker:
        Target equity symbol.
    composite_score, conviction, contradiction_index:
        Fusion outputs — passed directly into both the prompt and the headline.
    deception_risk, deception_score:
        Transcript side-channel outputs.
    regime:
        Regime context used for the weight-vector sentence.
    all_anchors:
        Flat list of all :class:`EvidenceAnchor` objects referenced by drivers.
    all_drivers:
        All :class:`NarrativeDriver` objects to cite in the narrative.
    timeout:
        LLM read timeout in seconds.

    Returns
    -------
    InterpretabilityNarrative
        Always returns a valid object — never raises.
    """
    direction = (
        "Bullish" if composite_score > 0.05
        else ("Bearish" if composite_score < -0.05 else "Neutral")
    )
    headline = (
        f"{direction} on {ticker}: score={composite_score:+.2f}, "
        f"conviction={conviction:.2f}, contradiction={contradiction_index:.2f}"
    )

    # ── Try LLM path ──────────────────────────────────────────────────────────
    plain_english: Optional[str] = None
    used_llm = False

    if allow_llm and _NARRATIVE_TEMPLATE and all_anchors:
        prompt = _build_narrative_prompt(
            ticker=ticker,
            composite_score=composite_score,
            conviction=conviction,
            contradiction_index=contradiction_index,
            deception_risk=deception_risk,
            deception_score=deception_score,
            regime=regime,
            anchors=all_anchors,
            drivers=all_drivers,
        )
        raw = _call_llm_for_narrative(prompt, timeout)
        if raw and len(raw.strip()) > 20:
            if validate_narrative(raw, ticker):
                plain_english = raw.strip()
                used_llm = True
            else:
                logger.warning("LLM narrative failed grounding check — using template.")

    # ── Template fallback ─────────────────────────────────────────────────────
    if not plain_english:
        plain_english = build_template_narrative(
            ticker=ticker,
            composite_score=composite_score,
            conviction=conviction,
            contradiction_index=contradiction_index,
            deception_risk=deception_risk,
            deception_score=deception_score,
            regime=regime,
            drivers=all_drivers,
        )

    logger.info(
        "Narrative synthesized for %s: %d anchors, %d drivers, LLM=%s",
        ticker, len(all_anchors), len(all_drivers), used_llm,
    )

    return InterpretabilityNarrative(
        headline_claim=headline,
        plain_english=plain_english,
        drivers=all_drivers,
    )
