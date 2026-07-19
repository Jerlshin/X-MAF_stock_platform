"""Safe native-library thread settings for the local research runtime.

XGBoost, NumPy, and Arrow can each initialize their own native thread pools.
On macOS, allowing those pools to initialize independently has caused the
OpenMP runtime to abort the process while the second LambdaMART model loads.
Configure them before any scientific-computing modules are imported.
"""

from __future__ import annotations

import os


NATIVE_THREAD_ENV_VARS = (
    "OMP_NUM_THREADS",
    "OPENBLAS_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
    "NUMEXPR_NUM_THREADS",
)


def _configured_thread_count() -> int:
    raw_value = os.getenv("INVESTMENT_RESEARCH_NATIVE_THREADS", "1")
    try:
        return max(1, int(raw_value))
    except (TypeError, ValueError):
        return 1


def configure_native_runtime() -> int:
    """Apply conservative defaults without overriding explicit shell values."""

    thread_count = _configured_thread_count()
    for variable in NATIVE_THREAD_ENV_VARS:
        os.environ.setdefault(variable, str(thread_count))
    return thread_count


NATIVE_THREAD_COUNT = configure_native_runtime()

