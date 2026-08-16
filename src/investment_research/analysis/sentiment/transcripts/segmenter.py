"""
Transcript segmenter — splits FMP earnings call text into structured speaker turns.

FMP transcript content arrives as a flat string.  This module parses it into:
  - :class:`SpeakerTurn` objects (speaker, role, section, text)
  - :class:`QAPair` objects that pair each analyst question with the immediately
    following executive answer
  - :class:`SegmentedTranscript` collecting all of the above

Parsing strategy
----------------
Rather than a single mega-regex, the parser uses a **line-by-line scanner**:
every line is tested against three attribution patterns in order of specificity.
Lines that do not match a new speaker are appended to the current turn's text.
This handles the full range of FMP formats reliably:

  Format A  ``Name -- Role: text``   or   ``Name - Role: text``
  Format B  ``Name (Role): text``
  Format C  ``Name: text``  (role inferred from context)
  Format D  Block: speaker name + optional role on separate lines, text below

The parser tries A→B→C for each line.  Format D is a post-hoc pass that runs
if A/B/C combined produce fewer than 2 turns.

Section boundaries are detected by simple keyword search (Q&A markers).
Turns that begin after the first Q&A marker are assigned ``section='qa'``.

No external dependencies — pure stdlib only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

# ---------------------------------------------------------------------------
# Role taxonomy
# ---------------------------------------------------------------------------

_EXECUTIVE_ROLE_MAP: dict[str, str] = {
    "chief executive officer": "CEO",
    "co-chief executive officer": "Co-CEO",
    "chief financial officer": "CFO",
    "chief operating officer": "COO",
    "chief technology officer": "CTO",
    "chief revenue officer": "CRO",
    "chief marketing officer": "CMO",
    "chief accounting officer": "CAO",
    "executive vice president": "EVP",
    "senior vice president": "SVP",
    "vice president": "VP",
    "president": "President",
    "chairman": "Chairman",
    "co-founder": "Co-Founder",
    "founder": "Founder",
    "director": "Director",
    "treasurer": "Treasurer",
    "investor relations": "IR",
    "head of investor relations": "IR",
    # abbreviations
    "ceo": "CEO",
    "cfo": "CFO",
    "coo": "COO",
    "cto": "CTO",
    "cmo": "CMO",
    "evp": "EVP",
    "svp": "SVP",
}

_ANALYST_KEYWORDS = frozenset({
    "analyst", "research", "equity research", "managing director",
    "senior analyst", "associate", "strategist",
})

_OPERATOR_KEYWORDS = frozenset({"operator", "moderator", "coordinator", "conference"})

_EXECUTIVE_CATEGORIES = frozenset({
    "CEO", "CFO", "COO", "CTO", "CRO", "CMO", "CAO",
    "EVP", "SVP", "VP", "President", "Chairman", "Co-CEO",
    "Co-Founder", "Founder", "Director", "Treasurer", "IR",
})


def _infer_category(canonical_role: str) -> str:
    low = canonical_role.lower()
    if canonical_role in _EXECUTIVE_CATEGORIES:
        return "executive"
    if any(k in low for k in _ANALYST_KEYWORDS):
        return "analyst"
    if any(k in low for k in _OPERATOR_KEYWORDS):
        return "operator"
    return "unknown"


def _parse_role_string(raw_role: str) -> Tuple[str, str]:
    """Map a raw role string to (canonical_role, category)."""
    low = raw_role.strip().lower()
    for key, canonical in _EXECUTIVE_ROLE_MAP.items():
        if low == key or low.startswith(key):
            return canonical, "executive"
    for kw in _ANALYST_KEYWORDS:
        if kw in low:
            return "Analyst", "analyst"
    for kw in _OPERATOR_KEYWORDS:
        if kw in low:
            return "Operator", "operator"
    return raw_role.strip().title(), "unknown"


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class SpeakerTurn:
    """One continuous speaking turn from a single participant."""

    speaker_name: str
    speaker_role: str     # 'CEO' | 'CFO' | 'Analyst' | 'Operator' | 'Unknown'
    role_category: str    # 'executive' | 'analyst' | 'operator' | 'unknown'
    text: str
    section: str          # 'prepared' | 'qa'
    turn_index: int
    is_question: bool     # True for analyst turns in the Q&A section


@dataclass
class QAPair:
    """A (question, answer) turn pair from the Q&A section."""

    question: SpeakerTurn
    answer: SpeakerTurn


@dataclass
class SegmentedTranscript:
    """Full structured output of :func:`segment_transcript`."""

    prepared_turns: List[SpeakerTurn] = field(default_factory=list)
    qa_turns: List[SpeakerTurn] = field(default_factory=list)
    qa_pairs: List[QAPair] = field(default_factory=list)
    raw_text: str = ""


# ---------------------------------------------------------------------------
# Section detection
# ---------------------------------------------------------------------------

_QA_RE = re.compile(
    r"question[- ]and[- ]answer"
    r"|q&a session"
    r"|\bq&a\b"
    r"|questions and answers"
    r"|open (?:the )?(?:lines?|phones?)(?: for questions)?"
    r"|we will now take questions"
    r"|we'll now begin the question"
    r"|please go ahead with (?:your )?questions",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Per-line attribution patterns
# ---------------------------------------------------------------------------

# Format A: "Name - Role: text"   or   "Name -- Role: text"
_PAT_A = re.compile(
    r"^([A-Z][A-Za-z\s\.\'\-]{1,40}?)\s+[-–]{1,2}\s+([A-Za-z][A-Za-z\s,\./&]{1,70}):\s+(.+)$"
)

# Format B: "Name (Role): text"
_PAT_B = re.compile(
    r"^([A-Z][A-Za-z\s\.\']{1,40}?)\s+\(([^)]{1,80})\):\s+(.+)$"
)

# Format C: "Name: text"
# Name must be 2–5 words, no sentence-ender in it, followed by colon + space + text
_PAT_C = re.compile(
    r"^([A-Z][A-Za-z\.\']{1,20}(?:\s+[A-Z][A-Za-z\.\']{1,20}){0,3}):\s+(.+)$"
)

# Helper: looks like a proper-noun attribution line (used for Format D)
_NAME_ONLY_RE = re.compile(r"^([A-Z][A-Za-z\.\']{1,20}(?:\s+[A-Z][A-Za-z\.\']{1,20}){1,3})\s*$")

# Short title/role line (no sentence punctuation)
_ROLE_ONLY_RE = re.compile(r"^([A-Z][A-Za-z\s,\./&]{3,70})\s*$")

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s{2,}")
_BRACKET_RE = re.compile(r"\[.*?\]")


def _clean(text: str) -> str:
    text = _BRACKET_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text)
    return text.strip()


def _looks_like_section_header(line: str) -> bool:
    """True for all-caps or title-case single-line section headings."""
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.isupper() and len(stripped) < 60:
        return True
    low = stripped.lower()
    return bool(_QA_RE.search(low))


# ---------------------------------------------------------------------------
# Line-by-line parser (Formats A, B, C)
# ---------------------------------------------------------------------------

def _parse_inline(lines: List[str]) -> List[Tuple[str, str, str]]:
    """Scan lines for 'Name[-Role]: text' attributions.

    Returns list of (speaker_name, raw_role, accumulated_text).
    """
    turns: List[Tuple[str, str, str]] = []
    current_name: Optional[str] = None
    current_role: str = ""
    current_text_parts: List[str] = []

    def flush():
        if current_name and current_text_parts:
            turns.append((current_name, current_role, " ".join(current_text_parts)))

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if _looks_like_section_header(stripped):
            # Section heading — don't attach to previous turn's text
            continue

        m = _PAT_A.match(stripped)
        if m:
            flush()
            current_name, current_role, current_text_parts = (
                m.group(1).strip(), m.group(2).strip(), [m.group(3).strip()]
            )
            continue

        m = _PAT_B.match(stripped)
        if m:
            flush()
            current_name, current_role, current_text_parts = (
                m.group(1).strip(), m.group(2).strip(), [m.group(3).strip()]
            )
            continue

        m = _PAT_C.match(stripped)
        if m:
            # Reject false positives: if the "name" part looks like a
            # sentence fragment (lowercase words, too long, contains commas)
            name_candidate = m.group(1)
            words = name_candidate.split()
            first_words_ok = all(w[0].isupper() for w in words)
            if first_words_ok and len(words) <= 5:
                flush()
                current_name, current_role, current_text_parts = (
                    name_candidate.strip(), "", [m.group(2).strip()]
                )
                continue

        # Continuation line
        if current_name:
            current_text_parts.append(stripped)

    flush()
    return turns


# ---------------------------------------------------------------------------
# Format D: block parser (name on own line, optional role, text below)
# ---------------------------------------------------------------------------

def _parse_blocks(text: str) -> List[Tuple[str, str, str]]:
    """Block-format parser: paragraphs separated by ≥2 blank lines."""
    paras = re.split(r"\n{2,}", text.strip())
    turns: List[Tuple[str, str, str]] = []

    i = 0
    while i < len(paras):
        para = paras[i].strip()
        if not para:
            i += 1
            continue

        lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        if not lines:
            i += 1
            continue

        first = lines[0]
        name_m = _NAME_ONLY_RE.match(first)
        if name_m and len(first.split()) <= 4:
            speaker = name_m.group(1)
            raw_role = ""
            body_lines = lines[1:]
            # Second line might be a role
            if body_lines and _ROLE_ONLY_RE.match(body_lines[0]) and not body_lines[0].endswith("."):
                raw_role = body_lines[0]
                body_lines = body_lines[1:]
            body = " ".join(body_lines)
            if not body and i + 1 < len(paras):
                i += 1
                body = paras[i].strip()
            if body:
                turns.append((speaker, raw_role, body))
        else:
            if turns:
                prev = turns[-1]
                turns[-1] = (prev[0], prev[1], prev[2] + " " + para)
        i += 1

    return turns


# ---------------------------------------------------------------------------
# Build SpeakerTurn objects
# ---------------------------------------------------------------------------

def _build_turns(
    raw_tuples: List[Tuple[str, str, str]],
    qa_boundary_line: int,
    all_lines: List[str],
) -> List[SpeakerTurn]:
    """Convert (name, raw_role, text) tuples into SpeakerTurn objects.

    ``qa_boundary_line`` is the line index where the Q&A section begins.
    We track an approximate line counter by scanning for the text snippet.
    """
    turns: List[SpeakerTurn] = []
    search_from = 0

    for idx, (name, raw_role, text) in enumerate(raw_tuples):
        canonical_role, role_cat = (
            _parse_role_string(raw_role) if raw_role else ("Unknown", "unknown")
        )
        # Infer operator from name if role is still unknown
        if role_cat == "unknown" and any(k in name.lower() for k in _OPERATOR_KEYWORDS):
            canonical_role, role_cat = "Operator", "operator"

        # Find the approximate line position of this turn to assign section
        snippet = text[:30].strip()
        found_line = None
        for li in range(search_from, len(all_lines)):
            if snippet and snippet[:15] in all_lines[li]:
                found_line = li
                search_from = li + 1
                break
        section = "qa" if (found_line is not None and found_line >= qa_boundary_line) else "prepared"

        cleaned_text = _clean(text)

        # Primary: analyst turns in Q&A are questions.
        # Heuristic fallback: in Q&A, unknown-role speakers whose text ends with
        # "?" or contains a question mark are treated as analysts (Format C).
        is_question = section == "qa" and role_cat == "analyst"
        if section == "qa" and role_cat == "unknown" and "?" in cleaned_text:
            is_question = True
            role_cat = "analyst"
            if canonical_role == "Unknown":
                canonical_role = "Analyst"

        turns.append(
            SpeakerTurn(
                speaker_name=name,
                speaker_role=canonical_role,
                role_category=role_cat,
                text=cleaned_text,
                section=section,
                turn_index=idx,
                is_question=is_question,
            )
        )
    return turns


# ---------------------------------------------------------------------------
# Q&A pair extraction
# ---------------------------------------------------------------------------

def _extract_qa_pairs(qa_turns: List[SpeakerTurn]) -> List[QAPair]:
    """Pair each analyst/questioner turn with the immediately following answer turn.

    Primary: analyst question → executive answer (roles explicitly known).
    Fallback: if no executive is found, accept any non-analyst, non-operator
    speaker as the answerer (handles Format C where all roles are inferred).
    """
    pairs: List[QAPair] = []
    i = 0
    while i < len(qa_turns):
        turn = qa_turns[i]
        if turn.is_question:
            # First, try to find an explicitly tagged executive
            j = i + 1
            while j < len(qa_turns) and qa_turns[j].role_category != "executive":
                j += 1
            if j < len(qa_turns) and qa_turns[j].role_category == "executive":
                pairs.append(QAPair(question=turn, answer=qa_turns[j]))
                i = j + 1
                continue
            # Fallback: accept the next non-question, non-operator turn
            j = i + 1
            while j < len(qa_turns) and (qa_turns[j].is_question or qa_turns[j].role_category == "operator"):
                j += 1
            if j < len(qa_turns):
                pairs.append(QAPair(question=turn, answer=qa_turns[j]))
                i = j + 1
                continue
        i += 1
    return pairs


# ---------------------------------------------------------------------------
# Main public function
# ---------------------------------------------------------------------------

def segment_transcript(raw_text: str) -> SegmentedTranscript:
    """Parse a raw FMP earnings call transcript into a :class:`SegmentedTranscript`.

    Tries inline patterns (Formats A→B→C) first; falls back to block parsing
    (Format D) if fewer than 2 turns are found.  Returns a single-turn
    ``Unknown`` document if nothing is parseable.

    Parameters
    ----------
    raw_text:
        Full transcript string from the FMP transcript endpoint.

    Returns
    -------
    SegmentedTranscript
        Structured representation with prepared turns, Q&A turns, and Q&A pairs.
    """
    if not raw_text or not raw_text.strip():
        return SegmentedTranscript(raw_text=raw_text)

    all_lines = raw_text.splitlines()

    # Find Q&A section boundary (line index)
    qa_boundary_line = len(all_lines)
    for li, line in enumerate(all_lines):
        if _QA_RE.search(line):
            qa_boundary_line = li
            break

    # ── Inline parser (Formats A, B, C) ──────────────────────────────────────
    raw_tuples = _parse_inline(all_lines)

    # ── Format D fallback ────────────────────────────────────────────────────
    if len(raw_tuples) < 2:
        raw_tuples = _parse_blocks(raw_text)

    # ── Ultimate fallback: whole text as one unknown turn ────────────────────
    if not raw_tuples:
        single = SpeakerTurn(
            speaker_name="Unknown",
            speaker_role="Unknown",
            role_category="unknown",
            text=_clean(raw_text),
            section="prepared",
            turn_index=0,
            is_question=False,
        )
        return SegmentedTranscript(
            prepared_turns=[single],
            raw_text=raw_text,
        )

    all_turns = _build_turns(raw_tuples, qa_boundary_line, all_lines)
    prepared = [t for t in all_turns if t.section == "prepared"]
    qa = [t for t in all_turns if t.section == "qa"]
    pairs = _extract_qa_pairs(qa)

    return SegmentedTranscript(
        prepared_turns=prepared,
        qa_turns=qa,
        qa_pairs=pairs,
        raw_text=raw_text,
    )
