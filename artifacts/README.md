# Artifact Locations

Generated artifacts are separated from source and datasets:

```text
artifacts/
├── models/
│   ├── us/
│   │   ├── fundamental/
│   │   ├── sentiment/
│   │   ├── regime/
│   │   └── chart_analysis/
│   └── india/
│       ├── fundamental/
│       ├── sentiment/
│       ├── regime/
│       └── chart_analysis/
├── backtests/
└── reports/
```

For the current runtime models, place US bundles under
`models/us/fundamental/lambdamart_v2_sector_regime/` and India bundles under
`models/india/fundamental/lambdamart_v3_bhavcopy/`.

When moving an existing model bundle, verify that
`final_model_manifest.json` does not contain a stale absolute
`canonical_model_path`.

