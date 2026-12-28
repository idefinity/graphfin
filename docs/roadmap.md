# Combined roadmap

The repository merges two work streams: multi-graph performance/distribution and
native time-series storage. Neither parent branch's plan alone describes delivery
of the combined product. This document coordinates them; historical PROJECT.md,
PLAN.md, REPORT.md and REVIEW.md remain evidence of their original work streams.

The direction is stronger operational qualification, stable series identity,
batched ingestion and bounded reads, integrated whole-graph sharding, and
historical analysis primitives — in that order where contracts force an order.

| Order | Deliverable | Exit criterion |
| --- | --- | --- |
| 1 | Merged release baseline | One identified merged build passes series, cluster and applicable lifecycle/client gates; failures and unsupported capabilities published |
| 2 | Stable series identity and metadata | Non-reused persisted identity survives scalar schema changes and reopen; reviewed collision-safe migration and downgrade policy |
| 3 | Useful mutable-series APIs | Batched/resumable ingestion, explicit duplicate policy, bounded reads/as-of access and streaming aggregates; paired finance/telemetry tests |
| 4 | Operational qualification | Active-reader pressure, in-flight transaction crashes, real backup/snapshot restore, full sanitizers, released-fixture compatibility and HA series reconciliation |
| 5 | Integrated whole-graph sharding | Real forwarding and receiver fencing, replicated placement authority and admin APIs; 3 shards × 3 replicas, 30k graphs through the public logical endpoint |
| 6 | Historical analysis primitives | Observation revisions, validity/knowledge-time graph selection, aligned windows and graph-selected multi-series computation |
| 7 | External analytics and lifecycle | Export and committed change delivery, lineage, retention, rollups and reproducible derived results |
| 8 | Migration and production scaling | Reviewed byte movement/catch-up/cutover with fencing and interruption recovery; measured workload budgets and completed soak |

Rows can proceed concurrently where contracts allow. Mutable batch work and
bounded reads need not wait for the whole historical model. Persisted history and
migration formats need identity/compatibility review first. Keep current DDL guards
until a safe series-identity migration exists.

Intra-graph sharding, cross-shard query execution and distributed graph transactions
are separate designs, not consequences of whole-graph placement. Financial models
and vendor-specific ingestion are application projects, not engine milestones.

## Series track progress

| Status | Item |
| --- | --- |
| done (merged in main via PR #8) | Item 3 first slice: `series.append_batch` — per-bucket merge (`SeriesStore::UpsertBatch` + transaction batch setters), last-wins within-batch duplicates, `written`/`replaced` stats, 100k points/call cap. No on-disk format change; point-cap split layout byte-identical to sequential ascending appends |
| done (this branch) | Item 3 as-of access: `series.as_of` (alias `series_as_of`) returns the newest point at or before a cutoff as a map or a scalar measure. `SeriesStore::AsOf` decodes at most one bucket; `Transaction::GetVertexSeriesAsOf` and `Transaction::GetEdgeSeriesAsOf` expose the read. Includes unit, golden, and REST wire tests plus the client contract. |
| TODO | Item 3 remainder: resumable ingestion and streaming aggregates |
| TODO | Open-bucket catalog (in-memory directory of the writable bucket per series) so per-symbol micro-batches stay cheap across calls |
| TODO | Segmented bucket format (TSB2) design, gated behind item 2's identity/compatibility review |

## Embedded track (GraphFin Embedded)

| Status | Item |
| --- | --- |
| done (this branch) | M0 feasibility: `GRAPH_FIN_EMBEDDED` build profile, server-free `graphfin::Database` (`Query`/`Exec`), `lgraph_cypher_lib` decoupled from `lgraph_server_lib`, Bolt result streaming compiled out, server-only procedures unregistered or guarded, smoke test and design doc (`docs/architecture/15-graphfin-embedded.md`) |
| TODO | Durability hardening, typed C ABI, Python package, public native series API, backup API, optional vector index, packaging and cross-platform qualification |

## Reorganization track (REVIEW.md follow-ups)

| Status | Item |
| --- | --- |
| done (merged in main via PR #8/#9) | PR fast checks vs main full suite; `pr-targeted` Docker gate disabled |
| done (merged in main via PR #8/#9) | `dev/phase0/` → `qa/local/`; experiment/sanitizer sources archived under `docs/architecture/evidence/phase0/` |
| done (merged in main via PR #8/#9) | `graphfin_server` alias, `lgraph_server` compat + smoke check |
| done (merged in main via PR #8/#9) | `test/suites.json` catalog; pr/merge/main/qa runners wired |
| done (merged in main via PR #8/#9) | Perf/soak tiers (`perf-smoke`, `perf-series`, `perf-soak`) split from the main correctness gate |
| TODO | Decide PR C++ slice: catalog has `pr-unit`, job currently disabled |
| TODO | Scope CodeQL c-cpp off PRs (settings change, not code) |
| TODO | GraphFin-tagged images + new lockfile; client/lib/storage migration per REVIEW stages |

## Queued product work

| Status | Item |
| --- | --- |
| TODO | Replace Prometheus monitoring with native GraphFin time-series monitoring |
| TODO | Recreate demo with real GraphFin structures + metrics demo; remove legacy demo |
| TODO | Release Python clients |
