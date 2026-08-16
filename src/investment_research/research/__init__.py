"""Offline ML lifecycle: datasets, panels, training, evaluation, diagnostics.

**Nothing outside this package may import it.** Runtime and research have
incompatible constraints: runtime must be deterministic, point-in-time safe,
cache-first, and cheap to import; research is exploratory, network-heavy,
XGBoost-heavy, and legitimately non-deterministic. Interleaving them forces the
report path to carry the training stack's weight and lets research mutability
drift toward the scoring path.

May depend on: platform, contracts, data (read), analysis (for parity
harnesses).
"""
