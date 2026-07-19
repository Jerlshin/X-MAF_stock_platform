# Chart Analysis Agent

This package is reserved for the upcoming chart/technical-analysis agent.

Keep its implementation behind a graph node contract that accepts the shared
orchestrator state and returns chart features, signals, evidence, diagnostics,
and version metadata. Store chart datasets under
`data/datasets/{market}/charts/` and trained artifacts under
`artifacts/models/{market}/chart_analysis/`.

