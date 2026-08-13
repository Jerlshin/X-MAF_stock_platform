# Long-Term Report Release Policy and Known Limitations

**Effective date:** 2026-08-13  
**Market scope:** India current-date reports  
**Public status:** technical implementation complete; organizational launch approval pending

## Supported universe and data gate

The current supported universe is the Nifty 500. Sector classification covers 500/500 names and
462/500 (92.4%) have an eligible fresh fundamental snapshot, above the 90% release-data gate.
Tickers below the scoring evidence threshold remain explicitly unscored. Historical reports are
supported only where point-in-time membership, classification, and evidence existed by the report
date.

## Versioned analytical policies

| Contract | Version | Public interpretation |
|---|---|---|
| Fundamental relative rank | `fundamental-rank-v3` | Peer-relative score; not fair value |
| Combined score | `combiner-v3` | Bounded research score with small context modifiers |
| Evidence | `confidence-v2` | Completeness and agreement; not forecast accuracy |
| Label stability | `label-stability-v1` | Long-term publication hysteresis |
| Capital returns | `capital-returns-v1` | Display-only ROIC/reinvestment analysis |
| WACC assumptions | `india-sector-wacc-range-v1-2026` | Broad sourced ranges, not point estimates |
| Valuation | `valuation-v1` | Separate reverse-DCF verdict and range |
| Long-term narrative | `long-term-analysis-v1` | Quantitative moat proxy, governance, thesis and scenarios |
| Serialized report view | `retail-view-v6` | Ten-section long-term report contract |

The relative score and valuation verdict are intentionally independent. No display-only Phase 6–8
factor changes the canonical scoring payload.

## Freshness and availability rules

- On-demand reports are cache-first; a warm-cache report makes zero provider calls.
- Annual and interim statement periods are separate. Interim periods may inform a complete TTM
  overlay but never masquerade as annual history.
- Missing facts remain unavailable rather than becoming zero or inferred values.
- Price return labels identify adjusted-close versus raw-close basis.
- Financial-sector companies do not receive the industrial invested-capital or free-cash-flow DCF
  method.
- Negative, insufficient, or structurally unstable free cash flow causes valuation to fail closed.
- Recent developments are optional context and do not control financial-section availability.

## Known limitations

- The stored Nifty 50 benchmark currently supports a one-year comparison; three- and five-year
  benchmark/excess returns remain unavailable.
- Related-party transaction analysis remains unavailable pending a validated point-in-time source.
- Promoter-holding direction is disclosed but unscored.
- Market-share evidence is shown only when a sourced observation exists; the moat label remains a
  quantitative proxy rather than an analyst judgement.
- CESC is used as the utility-business acceptance proxy, while the current canonical store maps it
  to `Energy`; this taxonomy limitation is disclosed in acceptance evidence.
- A fresh 462-snapshot release population contains no intentionally stale member. Stale-cache and
  circuit-breaker behavior is therefore validated by the Phase 4 integration suite rather than by
  falsifying a production snapshot's freshness.
- Offline sentiment model artifacts may be unavailable on a host. The pipeline records the model
  fallback and continues with neutral/bounded news treatment rather than making a network call.

## Operational capacity contract

The initial per-instance contract is two simultaneous cache-only three-stock reports. Two measured
waves (four reports) passed with zero provider calls, p95 total duration of 12.15 seconds, p95 PDF
render of 0.43 seconds, and p95 wave wall-time of 12.13 seconds. The budgets are 30 seconds total
and 10 seconds for PDF rendering. Evidence is recorded in
`tests/fixtures/phase8_launch_concurrency_2026-08-13.json`.

## Marketing and disclosure constraints

Permitted claims describe a relative research score, evidence sufficiency, display-only capital
returns, a separate valuation range, and measurable scenarios. Reports must not present internal
BUY/HOLD/AVOID labels, guarantee returns, describe evidence as forecast probability, or imply that
the quantitative moat proxy is a human analyst judgement.

Every report remains research-only, non-personalised information. Public marketing must wait for
model/product-owner sign-off of the Phase 3 post-backfill promotion review, data
licensing/source-display-rights approval, and final product/compliance approval of disclosures and
marketing claims.

The technical acceptance evidence is stored in
`tests/fixtures/phase8_release_acceptance_2026-08-13.json`.
