"""Fusion sub-package — precision-weighted consensus model."""

from .regime_weights import RegimeWeights, get_regime_weights, weights_from_state
from .precision_fusion import (
    FusionResult,
    ModalityInput,
    compute_mean_credibility,
    compute_modality_precision,
    fuse,
)
from .contradiction import (
    ContradictionResult,
    HypeInputs,
    compute_d_ir,
    compute_hype_score,
    evaluate_contradiction,
)

__all__ = [
    # regime_weights
    "RegimeWeights",
    "get_regime_weights",
    "weights_from_state",
    # precision_fusion
    "ModalityInput",
    "FusionResult",
    "compute_mean_credibility",
    "compute_modality_precision",
    "fuse",
    # contradiction
    "HypeInputs",
    "ContradictionResult",
    "compute_d_ir",
    "compute_hype_score",
    "evaluate_contradiction",
]
