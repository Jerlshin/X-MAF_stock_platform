import re
from typing import Dict, List, Any

class CorporateDeceptionParser:
    """
    A deterministic, heuristic risk engine. 
    It scans transcripts for academic indicators of executive evasion and linguistic hedging.
    """
    def __init__(self):
        # A curated matrix of phrases historically correlated with evasive corporate behavior
        # or smoothing over bad financial metrics.
        self.hedge_patterns = [
            r"\bto the best of our knowledge\b",
            r"\bas you know\b",
            r"\blook, let me characterize it this way\b",
            r"\bclear visibility is challenging\b",
            r"\btransitory headwinds\b",
            r"\bwell, what I can tell you is\b",
            r"\bmicroeconomic pressure\b",
            r"\bwe believe that eventually\b",
            r"\binherently uncertain\b",
            r"\bhard to quantify at this stage\b",
            r"\bthere is a lot of noise\b"
        ]

    def analyze_transcripts(self, body_text: str) -> Dict[str, Any]:
        """
        Executes the regex matrix against the text corpus to flag risk levels.
        """
        caught_hedges = []
        
        # We process lowercase text to make matching easier
        normalized_text = body_text.lower()
        
        for pattern in self.hedge_patterns:
            matches = re.findall(pattern, normalized_text, re.IGNORECASE)
            if matches:
                # Store the exact phrases caught
                caught_hedges.extend([m.strip() for m in matches])

        # Deduplicate the caught hedges
        unique_hedges = list(set(caught_hedges))
        match_count = len(unique_hedges)
        
        # Risk Classification Logic
        risk_level = "LOW"
        if match_count >= 4:
            risk_level = "HIGH"
        elif match_count >= 2:
            risk_level = "MEDIUM"

        return {
            "risk_level": risk_level,
            "hedges_detected": unique_hedges,
            "hedge_count": match_count
        }