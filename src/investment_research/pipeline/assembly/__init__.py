"""Run assembly — the composition root, split by responsibility.

`run_live_pipeline()` was one 1,733-line function-and-friends that gathered
inputs, resolved model features, applied the safety gate, built the ownership
overlay, loaded report evidence, wrote artifacts, and owned the replay branch.
Those are six jobs with six different reasons to change, and the module was the
convergence point for the CLI, the HTTP API, and every library caller.

Each module here does one of those jobs and is importable on its own, so a test
can exercise the ownership overlay without constructing a graph. `runner.py`
composes them; nothing here composes anything else.

Nothing in this package is imported eagerly.
"""
