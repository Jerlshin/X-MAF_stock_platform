"""Typed settings objects for **deployment topology**.

Where the databases are, where raw payloads land, where model artifacts live,
and how the India provider is configured. Scattered `os.getenv` calls for those
make deployment impossible to reason about and let a library import quietly
depend on the process environment.

**Scope, stated accurately.** This package used to claim that "configuration is
read here and nowhere else", which was never true and drifted further with every
provider added: 65 `os.getenv` reads live in 19 modules outside it — provider
credentials in `data/acquisition/`, explanation-provider selection in
`analysis/narration/`, and the sentiment cascade's calibration constants in
`analysis/sentiment/config.py`. A claim that broad is worse than no claim,
because it stops anyone looking.

What is actually guaranteed:

- Every read outside this package is **deferred** — inside a function or a
  constructor — except `analysis/sentiment/config.py`, which reads at import and
  therefore freezes its thresholds for the life of the process.
- No module mutates `os.environ` at import; `tests/test_no_import_side_effects.py`
  enforces that, and `platform/native_runtime.py` is the one documented
  exception.
- Centralising a read must never rename a variable: every documented
  environment variable keeps its exact name.
"""
