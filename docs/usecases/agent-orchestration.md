# Use case: a graph-backed orchestrator for long-running coding agents

Status: draft for review.
Scope: the problem, the use case stated concretely enough to test, and a
requirement-by-requirement gap analysis against the engine in this repository.
The data model and lifecycle that follow from "one workspace, one graph" are in
[`agent-workspace-db-design.md`](agent-workspace-db-design.md).
Everything claimed about the engine below was read from the code or from
`docs/architecture/`; nothing is projected from upstream TuGraph marketing.

---

## 1. The problem

An agent that works on a real codebase for hours fails in three predictable ways.

**Context rots.** Every file read, stack trace, failed patch and abandoned idea
lands in the same window. By the second hour the model is reasoning about its
own transcript rather than about the repository.

**A wrong turn costs the whole run.** A linear agent has one thread of
execution. When it dead-ends, the only recovery is to start again with a better
prompt, which throws away the work that was already correct.

**Parallelism needs shared state.** Five workers editing one repository need a
consistent answer to "what is done, what is in flight, what is blocked". Chat
history cannot answer that, and neither can a JSON file that three processes
are rewriting.

The proposal under evaluation: keep the plan in a graph database. Vertices are
units of work; edges are dependencies. A vertex carries its status, its
attempts, the artifact it produced, and the error that stopped it. The
orchestrator reads the graph to decide what may run next. A worker loads one
vertex's local context and nothing else. When a branch fails, the graph records
where it diverged, and the run resumes from there.

The point is unglamorous and correct: the plan becomes durable and shared, so
it outlives the process that wrote it and the context window that produced it.

---

## 2. The use case

Name: **orchestrated code change** — a repository-level task ("migrate the
billing module off the deprecated client", "add tenant isolation to the export
path") decomposed into a dependency graph of small, verifiable units.

### 2.1 Actors

| Actor | Lives where | Reads | Writes |
| --- | --- | --- | --- |
| Planner | LLM call, once per run | repository map, request | `Task` nodes, `DEPENDS_ON`, `ALTERNATIVE_OF` |
| Coordinator | stateless service, N replicas | ready set, leases, run status | task status, assignment, `Decision` |
| Worker | subagent with a bounded context | one task + its context bundle | `Attempt`, `Artifact`, status transition |
| Verifier | CI hook or LLM judge | task acceptance criteria | `Verification`, status `VERIFIED`/`FAILED` |
| Human | UI | graph, timeline, diffs | approve, abort, redirect, force-pivot |

The coordinator holds no plan in memory. Killing and restarting it must be
invisible to a run in progress. That single constraint drives most of the
requirements below.

### 2.2 Object model

| Label | Key properties | Notes |
| --- | --- | --- |
| `Run` | `id`, `repo`, `base_commit`, `goal`, `status`, `rev`, `budget_tokens`, `spent_tokens`, `created_at` | one per run; `rev` increments on every write in the run |
| `Task` | `id`, `title`, `spec`, `status`, `attempt`, `max_attempts`, `owner`, `lease_until`, `path_scope`, `acceptance`, `updated_at` | the schedulable unit |
| `Attempt` | `id`, `n`, `started_at`, `ended_at`, `outcome`, `error_class` | append-only |
| `Artifact` | `id`, `kind` (diff / worktree / test log / summary), `uri`, `sha256`, `bytes` | body lives in blob or object storage |
| `Decision` | `id`, `at`, `reason`, `chosen_task`, `rejected_task` | why the run pivoted |
| `Event` | `id`, `seq`, `at`, `kind`, `payload` | the app's own log; see gap G1 |

| Edge | From → To | Properties |
| --- | --- | --- |
| `DEPENDS_ON` | `Task` → `Task` | `kind` = `hard` \| `soft` |
| `ALTERNATIVE_OF` | `Task` → `Task` | `rank`, `rationale` |
| `PRODUCES` | `Attempt` → `Artifact` | |
| `VERIFIES` | `Task` → `Artifact` | `result` |
| `TOUCHES` | `Task` → `File` (code graph only) | |

Two graphs, not one: a **run graph** per active run (execution state), and a
**repository graph** per repository (files, symbols, call edges, chunk
embeddings). Section 2.6 explains why.

### 2.3 Task lifecycle

```mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> READY: all hard deps VERIFIED
    READY --> CLAIMED: coordinator wins the claim
    CLAIMED --> RUNNING: worker starts
    RUNNING --> VERIFIED: verifier passes
    RUNNING --> FAILED: error or failed check
    FAILED --> READY: attempt < max_attempts
    FAILED --> BLOCKED: attempts exhausted
    BLOCKED --> SUPERSEDED: an alternative is chosen
    CLAIMED --> READY: lease expired (reaper)
    RUNNING --> READY: lease expired (reaper)
```

Invariant: a task may enter `READY` only when every `hard` dependency is
`VERIFIED`, or is `SUPERSEDED` by a task that is `VERIFIED` and carries a
`Decision` recording the swap.

### 2.4 The flows, and what each asks of the store

**F1 — Plan.** Planner writes 50–300 `Task` nodes and their dependency edges in
a handful of transactions. Needs multi-row writes that commit atomically, and
idempotent re-planning (same task re-derived after a retry).

**F2 — Dispatch.** Coordinator asks: which tasks are ready? The hot path is a
single index scan, because readiness is stored, not derived:

```cypher
MATCH (t:Task) WHERE t.status = 'READY'
RETURN t.id, t.updated_at ORDER BY t.updated_at LIMIT 32
```

Readiness is promoted when a task is verified — one write per completion rather
than one anti-join per poll:

```cypher
// pseudo-Cypher; verify the v2 parser accepts this shape
MATCH (d:Task {id:$done})-[:DEPENDS_ON]-(t:Task)
WHERE t.status = 'PENDING'
  AND NOT EXISTS { MATCH (t)-[:DEPENDS_ON {kind:'hard'}]->(x:Task) WHERE x.status <> 'VERIFIED' }
SET t.status = 'READY'
```

The same query runs once over the whole run at coordinator start, to repair
promotions missed by a crash. If the parser rejects the anti-join form, express
it as `OPTIONAL MATCH` plus a count over the dependency list.

**F3 — Claim.** Must be atomic against other coordinators.

```cypher
MATCH (t:Task {id:$id})
WHERE t.status = 'READY'
SET t.status = 'CLAIMED', t.owner = $worker, t.lease_until = $now_plus_60s
RETURN t.id
```

Zero rows returned means someone else won. Under one-writer-per-graph this is
correct without any extra primitive.

**F4 — Execute and record.** Worker writes an `Attempt`, an `Artifact`
reference, and a status transition in one transaction. If the worker dies
between the git commit and the graph write, recovery must detect it (F6).

**F5 — Fail and pivot.** Mark the failed subtree `BLOCKED`, choose an
`ALTERNATIVE_OF` candidate, record the `Decision`, restore the workspace to the
fork point. The first three are graph writes. The fourth is git. The fifth —
reading the graph as it stood at the fork — has no primitive (G1).

**F6 — Crash recovery.** On coordinator start: find `CLAIMED`/`RUNNING` tasks
whose `lease_until` has passed, decide whether their side effects landed, and
return them to `READY`. Needs a reaper query and a heartbeat convention. The
engine has no TTL.

**F7 — Rollback.** Restore workspace to commit `C`, reset the failed subtree to
`READY` as of the fork. The git half is a `git worktree` operation. The graph
half needs state as of a past point (G1).

**F8 — Audit.** Three days later: why did the run do this? Answered by walking
`Decision` → `Attempt` → `Artifact`. Works only if the application wrote those
records; the engine keeps no history of its own.

**F9 — Learn.** At run end, project outcomes into the repository graph so the
next plan can reuse them ("this module took 6 attempts; split it finer"). A
cross-graph write, therefore eventually consistent (G7).

### 2.5 Load and durability targets

These are design targets for validation, not measurements. They are sized for
one team, one repository family, one server.

| Quantity | Target | Why this number |
| --- | --- | --- |
| concurrent runs | 10 | human review capacity, not machine capacity |
| tasks per run | 50–300 | finer than this and verification dominates |
| concurrent workers | 8 per run, 80 total | provider rate limits |
| status writes | 20/s steady, 300/s at fan-out | one write per worker per 2–5 s |
| graph reads | 200/s | context bundles and coordinator polls |
| context bundle | ≤ 32 KB | ≈ 8k tokens of code and notes |
| vector corpus | 20k chunks × 1024 dims | mid-size repository |
| run retention | 90 days | enough to debug and to learn from |
| RPO for committed status | 0 | a run must resume after a host loss |
| p95 single write | ≤ 20 ms | keeps the dispatch loop responsive |

At these numbers a single server has room to spare: the benchmark host measured
~713 reads/s and ~2.2k writes/s (`docs/architecture/07-scalability-risks.md`,
`lmdb_notls` A/B), and 300 writes/s of burst spread over ten graphs is not close
to that ceiling.

### 2.6 Deployment shape

One named graph per active run; one graph per repository; a small catalog for
the run registry (or `dbms.graph.listGraphs()` plus a tag property).

Why per run:

- LMDB gives **one writer per graph**. A run is the natural write domain, so ten
  runs do not queue behind each other.
- Graphs open lazily and are LRU-evicted, so a finished run costs almost
  nothing while it sits idle (`docs/architecture/10-graph-lifecycle-v2.md`).
- `dbms.graph.deleteGraph` is a clean retention primitive, and per-graph ACLs
  fall out for free.

What this costs:

- No cross-graph transaction. The run graph must contain everything needed to
  resume; anything written to the repository graph is a projection.
- `dbms.graph.listGraphs()` is O(N) per call
  (`docs/architecture/06-server-and-request-paths.md` §6).
- Snapshot and backup are whole-server and O(N) (G9), so per-run checkpointing
  is not available at this level.

Sizing: 10 runs/day × 90 days = 900 registered graphs; roughly 30 open at once
at 0.7–1.5 MiB each, so tens of MiB. Comfortable. The binding constraint
arrives much earlier than memory: **one thread per open graph** — at 1,000 open
runs you have 1,000 validator threads, and `max_open_graphs` defaults to 1,000.

---

## 3. What the engine does today

| Area | Current state | Evidence |
| --- | --- | --- |
| Property graph | labels, properties, secondary/composite/unique indexes, ACL by graph and by field | `src/core/index_manager.cpp`, `docs/architecture/03-metadata-and-acl.md` |
| Query | Cypher v1 (ANTLR) and v2 (geax), GQL partial; `MERGE`, `UNWIND`, variable-length patterns | `src/cypher/grammar/Lcypher.g4`, `docs/architecture/06` §4 |
| Transactions | ACID per graph; one writer, many readers; optional optimistic mode with commit-time validation | `docs/architecture/02-storage-and-transactions.md` §3 |
| Multi-graph | create/drop/mod/list, lazy open, LRU eviction, admission control, ACL per graph | `docs/architecture/10-graph-lifecycle-v2.md` |
| Series | typed measures on vertices and edges, `append`/`append_batch`/`update`/`update_cas`/`clear`, point/range/aggregate reads | `docs/architecture/09-series-client-contracts.md` |
| Vector | HNSW (vsag) per label; `db.addVertexVectorIndex`, `db.vertexVectorKnnSearch`, `db.vertexVectorRangeSearch` | `src/core/vsag_hnsw.{h,cpp}`, `procedure.h:1086-1135` |
| Algorithms | `algo.shortestPath` / `allShortestPaths` (bidirectional BFS); plugins for bfs, sssp, apsp, spsp, pagerank, wcc, scc, hits, and more | `procedure.h:1031-1050`, `procedures/algo_cpp/` |
| Full text | Lucene index, compile-time off (`ENABLE_FULLTEXT_INDEX`, default OFF) | `Options.cmake:94` |
| Backup | whole-server snapshot (`dbms.takeSnapshot`), request-level binlog, offline full backup | `docs/architecture/05-backup-restore-snapshot.md` |
| HA | 3-node braft, one global Raft group; series failover unqualified | `docs/architecture/04`, `docs/product.md` |
| Sharding | control plane only: catalog, placement, routing decision; no forwarding, no fencing, no client routing | `docs/architecture/12-sharding-status.md` |
| Clients | REST, RPC, Bolt (neo4j 4.4.6 verified), C++/Python | `docs/architecture/09` |

---

## 4. Gap analysis

Classification used below:

- **Fits** — supported today, documented and tested; use it as is.
- **App** — the engine has the primitive; the orchestrator must build the rest.
- **Engine-small** — a bounded change (procedure, config, index) with no format
  or compatibility risk.
- **Engine-deep** — a new capability with storage-format or cluster
  implications. Do not assume it exists.

### 4.1 Summary

| # | Requirement | Today | Class | Blocks v1? |
| --- | --- | --- | --- | --- |
| G1 | State as of a past point; branch and rollback | no as-of read; frozen clone graphs work once cloning is exposed | App + small | no |
| G2 | Atomic claim, lease expiry, idempotent retries | claim works; lease/dedup are app-side | App + small | no |
| G3 | Write throughput under 80 workers | ~2.2k writes/s measured, one writer per graph | Fits (with rules) | no |
| G4 | Ready set, dependency closure, pivot search | index scan works; promotion and closure are app code; no vertex-constrained paths | App + small | no |
| G5 | Code retrieval (semantic + structural) | vector index exists; rebuilt on every open | Engine-small | no, with pinning |
| G6 | Large artifacts, diffs, logs | blob table; no GC or size policy | App | no |
| G7 | Atomicity across run and repository graphs | not supported, by design | App (design rule) | no |
| G8 | Change notification instead of polling | absent; binlog is not a subscription | **Engine-deep** | no |
| G9 | Per-run backup, multi-node, graceful failover | whole-server snapshot; one Raft group; sharding unfinished | **Engine-deep** | constrains v1 shape |
| G10 | Query resource limits | no per-query deadline or row cap | Engine-small | no |
| G11 | Client ergonomics for a fleet | Bolt is thread-per-connection; collections arrive as JSON text | App | no |
| G12 | Git ↔ graph consistency | nothing in the engine knows about worktrees | App (hard) | yes, must be designed |

The engine already carries the core of this design: per-graph write domains, a
real vector index, point-to-point path algorithms, and multi-graph lifecycle with
lazy open. One requirement fits as it stands (G3). Four are application work on
primitives that exist (G6, G7, G11, G12). Three need a small engine change plus
application work (G1, G2, G4). Two remain genuinely open: push (G8) and
scale-out (G9).

### 4.2 G1 — Versioned state, branch, rollback

**Needed.** Read the graph as it stood when the run forked. Restore one run's
graph to that point without touching the other nine. Keep the series written
against those nodes consistent with the restore.

**Today.** `dbms.takeSnapshot()` copies **every graph on the server**, one at a
time, while holding `Galaxy::reload_lock_` for the whole run
(`docs/architecture/05` §1). There is no as-of read: stored values carry an LMDB
write-transaction id (`src/core/lmdb_table.cpp:133-166`), but nothing exposes it
to a query. Restore in place is stop-the-world: delete every graph directory,
copy the tree back, reopen (`Galaxy::LoadSnapshot`, `docs/architecture/05` §4).

**The answer, once a workspace is a graph.** Do not restore. Clone. A checkpoint
is a frozen copy of the workspace graph plus the git commit; a rollback points
the workspace at the frozen graph and resets the worktree. Nothing needs an as-of
query, because each checkpoint is a graph you can simply open. The design is
written out in [`agent-workspace-db-design.md`](agent-workspace-db-design.md) §6.

The pieces exist: `GraphManager::Backup` already copies one graph at a time
(`src/db/graph_manager.cpp:292-316`), `CreateGraphWithData` already registers a
graph from an existing `data.mdb`, and `LightningGraph::GetCurrentVersion()`
already returns a per-graph epoch. What is missing is a `clone` procedure
wrapping them, plus one defect: `CreateGraphWithData` writes the db secret
*before* overwriting `data.mdb`, so a clone inherits the source's secret and
fails `CheckDbSecret` on open. Flush after the copy and the path works.

**Consequence for v1.** Keep `Event` vertices with a monotonic `seq` anyway.
Checkpoints are coarse (every N completions or 10 minutes), and the event log
answers the question checkpoints cannot: what happened *between* two of them.
The two mechanisms answer different questions and both are cheap.

Series still do not help. They keep one mutable observation per timestamp with
no revision log (`docs/product.md`, capability table), so a price-style series is
the wrong shape for "what did the agent know at 14:02".

### 4.3 G2 — Leases and idempotency

**Needed.** A worker crash must not leave a task `CLAIMED` forever. A retried
tool call must not open two pull requests.

**Today.** The claim in F3 is correct without extra machinery because a graph
has one writer at a time (`docs/architecture/02` §3). What does not exist: a
TTL, a reaper, or a request-deduplication token. The series CAS is explicitly
*not* a dedup token, and the docs say replay is unsafe once another write has
intervened (`docs/architecture/09` §4).

**Work.** `lease_until` plus a heartbeat (one property write, or one series
append if you want the timing history), plus a reaper query at coordinator
start and every 30 s. For side effects, an `Idempotency {key, result_ref}`
label with a unique index — `db.addIndex(label, field, true)` supports it — and
the effect and the key written in the same transaction. Confirm that a duplicate
insert fails cleanly rather than silently overwriting; that is a one-line test.

### 4.4 G3 — Throughput and concurrency

**Measured today** (`docs/architecture/07`): ~713 reads/s, ~2.2k writes/s on the
benchmark host with a single graph; p50 0.22 ms.

**Structural limits worth designing around:**

- One writer per graph. Ten runs in ten graphs get real parallelism; ten runs in
  one graph serialize.
- Every REST/RPC request takes `Galaxy::reload_lock_` (read) and
  `Galaxy::acl_lock_` (read), and the Cypher allocator takes a process-wide
  mutex on **every allocation** (`docs/architecture/06` §5). These are per-process,
  not per-graph, so they bound the whole server, not one run.
- Bolt spawns one OS thread per authenticated connection
  (`src/server/bolt_handler.cpp:380`). A worker fleet on Bolt will hit thread
  limits long before it hits database limits. Use RPC or REST for workers.
- Cypher plan caches are `thread_local`, keyed by query text only
  (`src/cypher/execution_plan/scheduler.cpp:74,170`). With many threads, plan
  compilation repeats; keep the hot queries few and stable.

**Verdict.** Fine at the v0 targets. The rules that follow: never one graph for
the whole organisation; never Bolt for the worker fleet; keep the number of
distinct hot query strings small.

### 4.5 G4 — Ready set, closure, pivot search

**Today.** An index on `status` plus native in-edge lists makes the F2 query a
cheap index scan followed by degree-proportional lookups. `algo.shortestPath`
is a real bidirectional BFS (`src/cypher/procedure/procedure.cpp:3792`), and the
plugin directory has bfs, sssp, apsp, spsp, pagerank, wcc, scc, hits.

**Gaps.**

- No topological sort and no promotion helper. Each completion fans out to its
  dependents and re-checks their remaining hard dependencies. That is cheap, and
  every orchestrator still writes it. The one parser risk worth testing early is
  whether the v2 front end accepts the `NOT EXISTS { … }` subquery that makes the
  anti-join readable.
- `algo.*` path procedures filter **edges**, not vertices, and return one
  shortest path. "Find a path that avoids these failed nodes" is not
  expressible. Precompute `ALTERNATIVE_OF` at plan time, or add a plugin — the
  C++/Python plugin ABI already exists and `procedures/algo_cpp/` shows the
  shape.
- `db.subgraph(vids)` returns the **induced** subgraph over the ids you pass; it
  does not expand by depth (`procedure.cpp:107-152`). A context bundle needs the
  closure computed by the application in one or two extra round trips.

### 4.6 G5 — Code retrieval

**Today.** A genuine HNSW index per label with KNN and range search, driven by
`db.vertexVectorKnnSearch` / `db.vertexVectorRangeSearch`. That is more than
most graph databases ship.

**The catch.** The index is **rebuilt in memory on every graph open** by
scanning the label's detached property table
(`src/core/index_manager.cpp:97-147`). A 20k-chunk graph pays O(20k) every time
it is opened, and idle eviction defaults to 900 s
(`docs/architecture/10`). A repository graph that is opened once per hour will
rebuild once per hour.

**Work.** Keep the code graph pinned (`graph_idle_timeout_s` high for it, or a
dedicated server), or accept the rebuild. There is no hybrid planner: KNN
returns vertex ids, then you traverse in Cypher. No filter pushdown, so
"similar chunks in these files" is a KNN over the whole label followed by a
filter — size `top_k` accordingly.

Full text is compile-time off and needs a Java sidecar. If keyword search
matters, plan for it; do not assume it.

### 4.7 G6 — Artifacts

Blobs exist (`_blob_` table, blob manager), but there is no size policy, no GC,
and no retention. Put diffs and logs in object storage and keep a `sha256` and a
URI on the `Artifact` vertex. Do not put a 200 KB diff in a string property.

One protocol detail that bites clients: over REST and Bolt, `LIST`/`MAP` cells
arrive as **JSON text**, while RPC returns structured objects
(`docs/architecture/09` §1). Parse deliberately; a string property containing
`{"a":1}` is indistinguishable from a map by content.

### 4.8 G7 — Atomicity boundaries

No cross-graph transaction is promised, nested transactions are forbidden, and a
thread may be inside only one graph's transaction at a time
(`docs/architecture/02` §3). So F9 cannot commit together with the run state.

Design rule that follows: **the run graph is the source of truth for resumption;
the repository graph is a projection that can always be rebuilt from it.** Make
the projection idempotent, drive it from a watermark, and a crash costs a
recomputation rather than a corrupt repository graph.

### 4.9 G8 — Change notification

There is no subscription, watch, or CDC surface. The binlog is request-level,
off by default, and does not see Bolt writes
(`docs/architecture/05` §3, `06` §4).

At ten runs, polling is fine: one read of the run vertex's `rev` tells the
coordinator whether anything changed. At a hundred runs it becomes background
noise that competes with real reads for the same per-process locks. Keep `rev`
on the `Run` vertex from day one; it is the cheapest possible change feed.

### 4.10 G9 — Operability, and what it forbids

- **Snapshot** is whole-server and serial. At ten graphs it is fast; with real
  data it is O(bytes) across every graph, and it holds the reload lock in read
  mode for the whole copy, so any reload or config change waits behind it.
- **HA** is one global Raft group. Every write cluster-wide is ordered by it, so
  a three-node cluster does not raise write throughput; it raises availability.
  Series behaviour under failover is not yet qualified (`docs/product.md`).
- **Sharding** has a control plane and no data plane
  (`docs/architecture/12`): no request forwarding, no receiver-side fencing, no
  client-side routing.
- **Durability is off by default.** LMDB is opened with `MDB_NOSYNC` and
  `durable=false` (`docs/architecture/02` §4). A process crash loses nothing
  that reached the page cache; a host or power loss can lose the last commits.
  If RPO 0 is a requirement, enable the WAL and measure the cost.

**Therefore.** v1 is single-server. Replicate by periodic snapshot to a
standby, accept minutes of RPO on host loss, and make runs resumable from the
graph plus git — which is exactly what the event log in G1 buys you.

### 4.11 G10 — Query resource control

No per-query deadline or row cap is exposed. There is a per-user memory ceiling
(`dbms.security.setUserMemoryLimit`, enforced by the allocator monitor), which
fails a query after it has already spent the memory rather than before. A
runaway variable-length traversal holds the graph's single writer until it
finishes or trips that ceiling. Enforce `LIMIT`, `max_hops` and a bounded
`top_k` in the client; treat the task tracker's kill switch as an operator tool,
not a control plane.

### 4.12 G11 — Client ergonomics

Beyond the Bolt threading and JSON-text issues above: series range reads are
materialized, not cursors (`docs/product.md`), batched append caps at 100k points
per call, and `UNWIND`-leading single-part queries are not supported
(`docs/architecture/09` §5). Drive batches from a multi-row `MATCH`, one call
per element per transaction.

### 4.13 G12 — Git coupling

The hardest requirement, and the one no database can absorb. Nothing in the
engine knows a worktree exists. Every `Task` needs `base_commit` and
`worktree_ref`; every `Attempt` needs the commit it produced.

The failure mode is a torn write: the commit lands, the process dies before the
graph records it. Convention that survives it: write an `Attempt` with
`status = 'COMMITTING'` and the base commit **before** touching git, then
confirm with the resulting SHA. On recovery, any `COMMITTING` attempt is
re-derived by asking git what happened (`git log --since`, worktree HEAD). Never
trust the graph alone for "did the mutation land".

---

### 4.14 What the roadmap already covers

The combined roadmap (`docs/roadmap.md`) orders eight deliverables. Three of them
touch this use case, and one is easy to mistake for a solution.

**Item 6, historical analysis primitives** — observation revisions, validity and
knowledge-time graph selection, aligned windows. This is the closest thing in
the plan to "what did the agent know at 14:02", and it is worth being precise
about the difference. Item 6 gives *series* revisions and lets a query select
graph elements by their validity interval. The agent use case needs *graph state*
at a point: topology, properties and schema, restorable. Item 6 would supply the
audit half. It would not supply rollback.

**Item 3 remainder** — resumable ingestion, bounded reads, streaming aggregates.
Useful if per-node telemetry becomes a real workload; not needed for v1, whose
series writes are small and few.

**Item 5, integrated whole-graph sharding** — the eventual answer to G9, and
several phases away. The control plane exists; forwarding, fencing and client
routing do not. A v1 that assumes one server is consistent with the plan; a v1
that assumes three is not.

Two items are conspicuously absent, and both are on the critical path for this
use case: per-graph snapshot/restore, and a change feed. If this use case is
meant to justify engine work, those two belong on the roadmap, and they are
cheaper than what is already queued there. A per-graph snapshot is a directory
copy of an idle LMDB environment. A change feed is a monotonically increasing
`rev` per graph, exposed in the response header; the server already returns a
global monotonic value in `server_version` (it is the Raft log index,
`src/server/state_machine.cpp:423`). What is missing is the per-graph scope, not
the mechanism.

---

## 5. Verdict

The architecture is sound and the engine covers more of it than expected. The
graph is a good fit for the plan, the per-graph write domain is a good fit for a
run, and multi-graph lazy eviction is a good fit for a long tail of finished
runs. Vector search exists, which is not true of most graph databases of this
size.

Time is a smaller problem than it first looks, once a workspace is a graph: a
checkpoint is a frozen clone, and a rollback is a pointer swap. That needs one
procedure wrapping code that already exists (§4.2, and the design document).

Push is the one requirement with no workaround worth the name. There is no
change feed. The coordinator polls, which is fine at ten runs and wasteful at a
hundred.

Neither blocks a v1. Both should be stated as known costs in the design, because
they are the two places where a reviewer will assume the database does more than
it does.

A third assumption deserves the same treatment: **the git problem is the
application's**, in full. The graph stores references. Consistency between a
worktree and a node is a convention the orchestrator enforces, and it is where
the interesting bugs will live.

---

## 6. Build order

| Step | Work | Layer | Unblocks |
| --- | --- | --- | --- |
| 1 | Schema, indexes (`status`, `lease_until`), claim, ready set, reaper | App | a single-run demo that survives a coordinator restart |
| 2 | `Event` log + replay; `rev` on `Workspace` | App | audit, answers between checkpoints, cheap polling |
| 3 | Git convention: base commit, `COMMITTING` attempt, recovery from `git log` | App | crash safety for real edits |
| 4 | Repository graph with vector index, pinned open; closure-based context bundles | App + config | context isolation that actually reduces tokens |
| 5 | Pivot: `ALTERNATIVE_OF` ranking, `Decision` records, blocked-subtree marking | App | the feature the proposal is really about |
| 6 | `dbms.graph.clone` (secret flush after copy, copy outside the global locks) | Engine | checkpoints, branching, template-based creation |
| 7 | Change feed (or a documented `rev`-polling contract) | Engine | more than ~20 concurrent workspaces |

Steps 1–5 need no engine change. Step 6 is small and decides whether rollback is
a replay or a pointer swap, so it is worth asking for early. The full data model
and lifecycle are in [`agent-workspace-db-design.md`](agent-workspace-db-design.md).

---

## 7. What fails the design before it is built

Cheap tests, each of which can change the plan:

1. **Promotion at fan-out.** 5,000 tasks, 20,000 edges, one task with 500
   dependents, four completions per second. p95 for the promotion write, and for
   the `READY` scan the dispatcher runs. If either passes 20 ms, materialize a
   queue in a `Run.ready_json` field or move promotion into a plugin.
2. **Cold open with vectors.** 20k chunks × 1024 dims. How long from
   `graph_idle_timeout_s` expiry to first KNN result? If over 2 s, pin the graph.
3. **Claim contention.** 8 workers, 200 claims/s, one graph. Any failed claims
   that should have succeeded, or latency spikes?
4. **Torn write.** `kill -9` between commit and graph write, with
   `durable=false`. Does the committed status survive a process crash? Does it
   survive a host reset? The answers are different.
5. **Snapshot cost with real data.** 1 GB run graph, `dbms.takeSnapshot()`.
   How long does it hold the reload lock, and what does concurrent write latency
   look like meanwhile?

If (1) and (2) come back healthy, the design runs on one server for a long time,
and the engine work in step 6 is a convenience rather than a prerequisite.
