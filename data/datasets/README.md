# Dataset Locations

Large datasets are intentionally ignored by Git. Move or link existing dataset
folders into these canonical locations:

| Existing content | New location |
|---|---|
| US LambdaMART panels/splits | `us/lambdamart/<version>/` |
| US fundamental statements | `us/fundamentals/` |
| US price history | `us/prices/` |
| US chart/technical features | `us/charts/` |
| India LambdaMART panels/splits | `india/lambdamart/<version>/` |
| India bhavcopy stores | `india/bhavcopy_stores/` |
| India fundamentals | `india/fundamentals/` |
| India chart/technical features | `india/charts/` |
| News/transcript/social inputs | `sentiment/raw/` |
| Prepared sentiment datasets | `sentiment/processed/` |
| Macro series shared by markets | `shared/macro/` |
| Other alternative data | `alternative/` |

Recommended version names matching the current code are
`us/lambdamart/v2_sector_regime/` and
`india/lambdamart/v3_bhavcopy/`.

Never commit provider credentials, licensed data, or large parquet/CSV files.

