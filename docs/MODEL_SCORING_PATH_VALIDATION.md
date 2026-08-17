# Model-Scoring Path — Validation Attempt

**Date:** 2026-08-17
**Scope:** close the one gap left open by `docs/FINAL_ARCHITECTURE_AUDIT.md` §19 criterion 15 —
*"The model-scoring path was never executed because the required model artifacts were not present."*
**Outcome:** **NOT CLOSED.** The artifacts are absent from this checkout and cannot be restored here
without retraining, and the training inputs are absent too. No substitute was manufactured.

Everything below was executed. No production code, scoring semantics, model weights, or
architecture was changed by this work.

---

## 1. What the scoring path requires

Resolved by calling the production resolvers (`get_market_model_config`,
`MARKET_CONTRACT_CONFIGS`, `DEFAULT_MODEL_FEATURE_PANELS`) rather than by reading paths out of
documentation. Every path below is what the running code asks for.

### INDIA — `lambdamart_v3_bhavcopy` (policy status `conditional`)

| # | File | Read by | Status |
|---|---|---|---|
| 1 | `artifacts/models/india/fundamental/lambdamart_v3_bhavcopy/final_model_artifacts_12m/final_model_manifest.json` | `model_scorer._load_bundle` | **MISSING** |
| 2 | `…/final_model_artifacts_12m/feature_columns.json` | `feature_contract.from_artifact_dir` **and** `_load_bundle` | **MISSING** |
| 3 | `…/final_model_artifacts_12m/<booster named by manifest.canonical_model_path>` | `inference.score_frame` | **MISSING** |
| 4 | `…/final_model_artifacts_blended/final_model_manifest.json` | `_load_bundle` | **MISSING** |
| 5 | `…/final_model_artifacts_blended/feature_columns.json` | `_load_bundle` | **MISSING** |
| 6 | `…/final_model_artifacts_blended/<booster>` | `inference.score_frame` | **MISSING** |
| 7 | `…/final_model_comparison/ensemble_validation_summary.json` | `_read_selected_method` | **MISSING** |

`ownership_promotion_evidence.json` is **not** required for this bundle: the India contract carries
no `ownership_` columns, so `validate_artifact_ownership_promotion` returns `None` without reading a
file. The India `MarketModelConfig` declares `calibrator_bundle_path=None`, so no calibrator bundle
is required either.

### US — `lambdamart_v2_sector_regime` (policy status `quarantined`)

The same seven files under `artifacts/models/us/fundamental/lambdamart_v2_sector_regime/`, plus
`final_model_comparison/calibrator_bundle.json`. **All MISSING.** Note that US could not score even
if present: `config/model_safety.json` quarantines it, and that gate fires before any artifact is
opened (verified in §4).

### Panels, also missing

| File | Role |
|---|---|
| `data/datasets/india/lambdamart/v3_bhavcopy/training_inputs/lambdamart_raw_IN_prepared.parquet` | Both the runtime fallback panel (`DEFAULT_MODEL_FEATURE_PANELS["INDIA"]`) and the live builder's sector reference universe (`DEFAULT_INDIA_REFERENCE_PANEL`) |
| `data/datasets/india/lambdamart/v3_bhavcopy/lambdamart_raw_IN.parquet` | Raw training panel |
| `data/datasets/india/bhavcopy_stores/bhavcopy_prices.parquet` | Training price store |
| `data/datasets/india/bhavcopy_stores/benchmark_levels.parquet` | Training benchmark store |
| `data/datasets/india/bhavcopy_stores/pit_membership.parquet` | Point-in-time membership store |

`artifacts/models/**` contains only `.gitkeep` files, and has never contained anything else: the
only commit touching those paths is the initial one, and it added `.gitkeep` alone.

---

## 2. How the repository normally obtains these artifacts, and whether they can be restored

**There is no download mechanism.** No registry URL, bucket, or fetch script exists anywhere in the
repository. The only documented production route is offline training followed by explicit
promotion:

```
research/models/validate_lambdamart_dataset.py   panel/schema/lineage validation
research/models/train_lambdamart_walk_forward.py walk-forward evidence
research/models/train_lambdamart_final.py        final bundle construction
research/models/compare_lambdamart_final_models.py  ensemble_validation_summary.json
research/panels/parity_harness.py                historical/live feature parity
investment-research-audit-panel                  panel audit (blocking, non-zero exit)
```

README §"Models, training, and promotion safety" states the rule the code enforces: *a successful
training process does not auto-promote a model.*

**Can they be legitimately restored?** Not from this checkout, and not by me:

- **Not from git.** Never committed; `artifacts/` is git-ignored except for `.gitkeep`/README.
- **Not from disk.** A filesystem search for `final_model_manifest.json`, `feature_columns.json`,
  and `*lambdamart*` across the user tree returned nothing.
- **Not by retraining** — which was in any case explicitly excluded from this task. Every training
  input listed in §1 is also absent, so the training route is independently blocked. Rebuilding
  them means re-deriving the bhavcopy stores and the raw panel from the canonical store, then
  running walk-forward, final training, comparison, panel audit, and parity — a research programme,
  not a restore.

**They do exist somewhere off this checkout.** Four committed manifests in `runtime/manifests/`
carry model output produced when the bundles were present, and they name the artifacts:

| Field | Value |
|---|---|
| `model_artifact_versions.primary` | `india_lambdamart_v1_12m` |
| `model_artifact_versions.challenger` | `india_lambdamart_v1_blended` |
| `model_ensemble_method` | `weighted_rank_60_40` |

So the correct restore is an **operator action**: copy the real `india_lambdamart_v1_12m` and
`india_lambdamart_v1_blended` bundles back into the two artifact directories in §1, together with
the `final_model_comparison/ensemble_validation_summary.json` that selected
`weighted_rank_60_40`.

### Verification checklist for a restored India bundle

`live-20260812T143430Z-CESC.NS-COALINDIA.NS-GAIL.NS.manifest.json` stores the aligned model feature
frame from a real scored run: 199 columns, whose first seven are exactly the metadata block
`align_frame` emits (`query_id, ticker, rebalance_date, market, sector, query_id_mkt,
query_id_sector`). Columns 8–61 are therefore the 54 India contract features in artifact order, and
column 62 begins the non-contract remainder (`fundamental_available_at`, …). A restored
`feature_columns.json` should match this list exactly:

```
price_close, price_momentum_{1m,3m,6m,9m,12m}, price_volatility_{1m,3m,6m,12m},
price_drawdown_{6m,12m}, price_to_50dma, price_52w_high_gap, price_52w_low_gap,
price_to_200dma, avg_volume_3m, avg_delivery_qty_3m, avg_delivery_pct_3m,
volume_trend_1m_12m,
then, for each of price_momentum_{1m,3m,6m,9m,12m}, price_volatility_{1m,3m,6m,12m},
price_drawdown_{6m,12m}, price_to_50dma, price_to_200dma, price_52w_high_gap,
price_52w_low_gap, avg_volume_3m, volume_trend_1m_12m:
    <name>_sector_percentile, <name>_sector_zscore
```

This is **inferred from the manifest's column layout, not read from an artifact.** It is offered as
a cross-check for a restored bundle, and no file was written from it.

---

## 3. Environment actually used

| Item | Value |
|---|---|
| Interpreter | `../venv/bin/python`, Python 3.13.12 |
| xgboost / pandas | 3.4.1 / 3.0.5 |
| India canonical store | `runtime/cache/india_ingestion.sqlite`, 1.99 GB — 4,256,825 price bars, 4,018 symbols, 501 company snapshots, 20,271 financial periods, 19,061 corporate actions |
| Snapshot cache | `runtime/cache/fundamental_agent_live.sqlite` — 537 INDIA derived snapshots as of 2026-08-13 |
| Ownership store | `runtime/cache/ownership_live.sqlite` — 190 snapshots, 495 deal events |

This is materially warmer than the audit assumed. `docs/FINAL_ARCHITECTURE_AUDIT.md` §19 and
`CLAUDE.md` both describe the India cache as unpopulated; it is populated. That changed what could
be executed here — but not the model gap, which is artifact-bound.

---

## 4. What was executed

### 4.1 Artifact resolution through the production entry points

```
load_lambdamart_feature_contract("INDIA")
  -> FileNotFoundError: Missing LambdaMART feature contract:
     artifacts/models/india/fundamental/lambdamart_v3_bhavcopy/final_model_artifacts_12m/feature_columns.json
ModelScoringService.for_market("INDIA")
  -> FileNotFoundError: Missing JSON file:
     …/final_model_artifacts_12m/final_model_manifest.json
```

US raises identically against its own paths. Both fail closed with the missing path named.

### 4.2 A real warm-cache production run

```python
run_live_pipeline(
    ["CESC.NS", "COALINDIA.NS", "GAIL.NS"],
    market="INDIA", as_of_date="2026-08-13",
    refresh_data=False, use_live_model_features=True,
    save_report=False, save_manifest_snapshot=False,
    label_history_db_path=<scratch copy>,   # keeps tracked decision_history.sqlite clean
)
```

`socket.connect`, `connect_ex`, and `getaddrinfo` were replaced with raising guards for the whole
run. Result:

| Measurement | Value |
|---|---|
| Outcome | completed, 3/3 tickers scored, 72,374-char report |
| Total duration | 2,492 ms (`model_features` 233 ms, `combiner` 1,117 ms) |
| **Provider calls** | **0** |
| **Network attempts** | **0** (guard never fired) |
| Cache hits | 10 — every India requirement served `source: india_store` |
| `model_feature_frame` in state | `None` |
| `ModelScoringService` constructions | **0** |

Model path diagnostics, verbatim:

```
data:live_india_model_features=error:Missing LambdaMART feature contract: …/final_model_artifacts_12m/…
data:model_feature_panel=unavailable (live_error:Missing LambdaMART feature contract: …)
model_feature_source: none
model_feature_safety: None
```

All thirteen `ENSEMBLE_OUTPUT_FIELDS` were present on every output row and every one was `None`.
The run fell back to deterministic scoring, which is the specified behaviour.

**Note on the failure point:** India feature construction is itself blocked by a *model* artifact.
`build_live_india_model_frame` calls `load_lambdamart_feature_contract("INDIA")` before it touches
price history, so the missing `feature_columns.json` stops feature construction, not just scoring.
The 4.2 M bars in the store cannot be turned into a contract-shaped frame without it.

### 4.3 The runtime model-safety gate, on the real policy file

`analysis/model_integrity.py::assess_runtime_model_frame` against `config/model_safety.json`:

| Case | `allowed` | `artifact_status` | findings |
|---|---|---|---|
| US, fresh frame | `False` | `quarantined` | `artifact_quarantined` |
| INDIA, frame dated 2026-08-13, decision 2026-08-13 | `True` | `conditional` | none (`panel_age_days=0`) |
| INDIA, frame dated 2025-01-01, decision 2026-08-13 | `False` | `conditional` | `stale_model_panel` (`panel_age_days=589`, ceiling 120) |

`resolve_model_feature_frame(market="US", …)` returned
`status=quarantined:artifact_quarantined` with `frame=None`, having done **no** live feature work —
the gate fires before the network-backed path, as documented.

### 4.4 Research isolation, measured by execution

After exercising the full model-feature path in-process: **0** modules matching
`investment_research.research.*` in `sys.modules`, out of 44 `investment_research` modules loaded.

### 4.5 Replay determinism and replay-mode network

`live-20260812T143430Z-CESC.NS-COALINDIA.NS-GAIL.NS.manifest.json` — the one manifest carrying
model-scored outputs — replayed twice through `run_live_pipeline(replay_manifest=…)` under the
socket guard:

- both replays produced `be1ba846edd0dfa3644be2a629bc07b55aeb6a44912599882f3b8003f727994b`
- that value equals the `observed_replay_digest` recorded in
  `tests/fixtures/replay_corpus_baseline.json`
- bundle digest re-verified: `bba19a51…4bf8`
- **0** network attempts; `ModelScoringService` constructed **0** times (replay prefills outputs by
  design, so it does not re-score)
- the replayed rows carry the recorded model fields unchanged, e.g. `CESC.NS model_score_12m
  =-0.04999072104692459, ensemble=0.4, bucket=MEDIUM`

With `strict_replay=True` this manifest raises `Replay scoring digest mismatch: expected
ee4a1b0d…, got be1ba846…`. **This is the documented condition, not a defect:** the manifest's own
`expected_scoring_digest` was written under `combiner-v2`/`confidence-v1` and the code is at
`combiner-v3`/`confidence-v2` (`docs/ARCHITECTURE_MIGRATION_STATUS.md` §2). `test_replay_corpus.py`
asserts against the measured baseline for exactly this reason, and it passes.

### 4.6 Tests

| Command | Result |
|---|---|
| `pytest tests/test_replay_corpus.py tests/test_import_closure.py tests/test_model_integrity.py tests/test_model_integrity_ownership_rows.py tests/test_model_scorer.py tests/test_ingestion_determinism.py tests/test_point_in_time_boundary.py tests/test_contract_versions.py tests/test_report_golden.py tests/test_architecture_boundaries.py -q` | **87 passed, 1 skipped** |
| `pytest tests -q` (full suite) | **839 passed, 13 failed, 7 skipped, 31 subtests passed** |

The 13 failures are the documented environmental set, unchanged in cause:

- **10 in `test_live_model_feature_path.py`** — every one is
  `FileNotFoundError: Missing LambdaMART feature contract: …/final_model_artifacts_12m/feature_columns.json`.
  These are the dark tests this task set out to light, and they remain dark.
- **`test_phase2_peer_semantics`** — `FileNotFoundError: India membership store is missing:
  data/datasets/india/bhavcopy_stores/pit_membership.parquet`.
- **`test_api_ui::test_india_ticker_api_exposes_index_and_sector_filters`** — the store's symbol row
  for RELIANCE has an empty `sector`. (The migration status attributes this to "no sector or symbol
  rows"; the store in fact has 4,018 symbol rows, and the failure is an empty sector *column value*.
  Same class — missing data, not a defect — but the recorded cause is imprecise.)

---

## 5. Validation checklist

| # | Item | Status |
|---|---|---|
| 1 | Model artifacts load successfully | **NOT VERIFIED** — fail-closed observed instead |
| 2 | Feature construction succeeds | **NOT VERIFIED** — blocked by the same missing `feature_columns.json` |
| 3 | Feature contract matches model contract | **NOT VERIFIED** |
| 4 | Scoring executes | **NOT VERIFIED** |
| 5 | Expected output schema produced | **PARTIAL** — all 13 `ENSEMBLE_OUTPUT_FIELDS` present and correctly `None`; never populated by a model |
| 6 | Model integrity checks pass | **PARTIAL** — the runtime safety gate was executed against the real policy in all three states (§4.3); promotion-evidence verification against a real bundle was not |
| 7 | Runtime inference does not import research-only modules | **VERIFIED** — 0 research modules (§4.4); `test_import_closure.py` passes |
| 8 | Replay/determinism intact | **VERIFIED** (§4.5) |
| 9 | No unexpected network in historical/replay mode | **VERIFIED** — 0 attempts in both the warm live run and the replays |
| 10 | Relevant existing scoring/model-integrity tests pass | **VERIFIED** — `test_model_scorer`, `test_model_integrity`, `test_model_integrity_ownership_rows` all pass; 10 in `test_live_model_feature_path` remain dark |

**Criterion 15 of the audit's definition of done remains NOT MET.**

Two *other* unmet criteria did move, as a by-product of the warm store:

- **Criterion 16 — "a warm-cache run making zero provider calls, verified"** is now **met**: §4.2
  observed 0 provider calls and 0 socket attempts through a complete report run, which the audit
  could only verify by reading call sites.
- Criterion 17 (PDF render inspection) was not attempted; it is outside this task.

---

## 6. Defects found

**None.** Every failure observed was a missing input, reported by the code with the missing path
named, in the fail-closed direction the design specifies. No production code was modified.

One coverage observation, not a defect: `analysis/fundamental/inference.py::score_frame` — the
function that loads the XGBoost booster and predicts — is **not exercised by any test.** All three
scoring tests in `test_model_scorer.py` patch
`investment_research.analysis.fundamental.model_scorer._score_frame`. So real booster load and
prediction is dark both at runtime (no artifact) and in the suite (always mocked). Restoring the
bundles lights both at once.

---

## 7. Remaining limitations

- The inference contract — the guarantee that training and scoring cannot diverge — is still
  verified by structure and argument only, exactly as `docs/FINAL_ARCHITECTURE_AUDIT.md` §6 states.
- No real model prediction has been observed in this environment.
- The India live feature builder has never produced a frame here; its 4.2 M available price bars are
  unreachable without the contract file.
- The audit's gate stands: **before any feature work touches scoring or model behaviour, restore
  `india_lambdamart_v1_12m` and `india_lambdamart_v1_blended` and re-run this validation.**
  Feature work that does not touch scoring is unaffected.
