# Workspace-per-graph: database design

Scope: the data model, the transaction boundaries, the lifecycle and the failure
semantics for an agent orchestrator that keeps one workspace in one named graph.
Read `agent-orchestration.md` for the use case itself; this document assumes the
decision it ends with — **a workspace is a graph** — and works out what that
implies at the storage layer.

Status: design draft. Numbers marked *(measured)* come from
`docs/architecture/07` and `10`; everything else is arithmetic from those
numbers or an open measurement listed in §13.

---

## 0. What the premise buys, and what it still costs

One workspace per graph gives four things for free, because they are properties
of the existing engine rather than features to build:

| Property | Where it comes from |
| --- | --- |
| Write isolation | LMDB allows one writer per graph; two workspaces never contend |
| Cheap cold storage | idle graphs are evicted; a finished workspace costs a catalog row (~150–200 B) |
| Independent schema | each graph carries its own labels and indexes |
| Trivial deletion | `dbms.graph.deleteGraph` drops the directory |

It does **not** give history. A graph still has no as-of read, and there is
still no per-graph snapshot in the API. The design below answers that with
copy-on-write: **a checkpoint is a cloned graph, and a rollback is a pointer
swap**. That keeps restore out of the write path entirely, for the reasons in
§6.2.

Three costs follow from the premise and should be stated up front:

1. **No cross-graph query.** Anything that spans workspaces needs a catalog
   graph, kept eventually consistent.
2. **Schema lives in every graph.** A new field is N `ALTER`s, so migration
   moves to a versioned, lazy path (§9).
3. **Graph count is a resource.** Each open graph is a thread, an fd, and
   ~0.7–1.5 MiB *(measured)*. The open set, not the registered set, is what
   costs.

---

## 1. The four spaces

```mermaid
flowchart LR
    C["catalog<br/>Workspace, Repo, Agent"]
    R["repo_&lt;slug&gt;<br/>File, Symbol, Chunk + vectors"]
    W1["ws_01J8...<br/>run state"]
    W2["ws_01J9...<br/>run state"]
    K1["cp_01J8_014<br/>frozen clone"]
    W1 -.->|clone| K1
    C --- W1
    C --- W2
    C --- R
```

| Space | Cardinality | Lifetime | Write rate |
| --- | --- | --- | --- |
| `catalog` | 1 per server | permanent | lifecycle events only |
| `ws_<ulid>` | 1 per active workspace | days | the hot one |
| `repo_<slug>` | 1 per repository | permanent, rebuilt | batch, on merge |
| `cp_<ulid>_<seq>` | 1 per retained checkpoint | days | write-once, read rarely |

Checkpoint graphs are ordinary graphs, kept closed. They exist so that a
rollback is an open, not a restore.

Rule that keeps the catalog from becoming a bottleneck: **the catalog records
lifecycle transitions, never heartbeats or task progress.** A workspace writes
to itself; it writes to the catalog when it is created, archived, or deleted.

---

## 2. Workspace schema

All labels are created with `db.createVertexLabel(label, primary_field, …)` and
`db.createEdgeLabel(label, …)`. Vertex labels created that way use detached
property storage, which is the procedure's default
(`src/cypher/procedure/procedure.cpp:1170`).

```mermaid
erDiagram
    Workspace ||--o{ Task : owns
    Task ||--o{ Attempt : "attempted by"
    Attempt ||--o{ Artifact : produces
    Task ||--o{ Decision : "decided on"
    Task }o--o{ Task : DEPENDS_ON
    Task }o--o{ Task : ALTERNATIVE_OF
    Task }o--o{ Path : TOUCHES
    Workspace ||--o{ Checkpoint : snapshots
    Workspace ||--o{ Event : logs
```

### 2.1 Vertices

| Label | Primary | Fields | Indexes |
| --- | --- | --- | --- |
| `Workspace` | `id` STRING | `schema_version` INT32, `owner` STRING, `repo` STRING, `git_ref` STRING, `parent` STRING, `fork_epoch` INT64, `status` STRING, `created_at` DATETIME, `updated_at` DATETIME | — |
| `Task` | `id` STRING | `title` STRING, `spec` STRING, `status` STRING, `priority` INT32, `attempt` INT32, `max_attempts` INT32, `owner` STRING, `lease_until` DATETIME, `acceptance` STRING, `tokens_in` INT64, `tokens_out` INT64, `cost_micros` INT64, `created_at` DATETIME, `updated_at` DATETIME | `status`, `lease_until` |
| `Attempt` | `id` STRING | `task_id` STRING, `n` INT32, `started_at` DATETIME, `ended_at` DATETIME, `outcome` STRING, `error_class` STRING, `commit_sha` STRING, `worktree` STRING | `task_id` |
| `Artifact` | `id` STRING | `kind` STRING, `uri` STRING, `sha256` STRING, `bytes` INT64, `created_at` DATETIME | `sha256` |
| `Decision` | `id` STRING | `at` DATETIME, `kind` STRING, `reason` STRING, `chosen` STRING, `rejected` STRING, `evidence_ref` STRING | — |
| `Path` | `path` STRING | `lang` STRING | — |
| `Checkpoint` | `id` STRING | `seq` INT64, `at` DATETIME, `git_commit` STRING, `graph_epoch` INT64, `graph_name` STRING, `kind` STRING, `bytes` INT64, `status` STRING | `seq` |
| `Event` | `id` STRING | `seq` INT64, `at` DATETIME, `kind` STRING, `payload` STRING, `actor` STRING | `seq` |

`Path` exists because a list is not a field type here. The declared field types
stop at scalars, `BLOB`, `POINT` and `FLOAT_VECTOR`
(`src/core/field_data_helper.h:71-93`), so a task's file scope cannot be a
multi-valued property. Modelling it as a vertex buys a query that matters:
which two running tasks are about to edit the same file.

```cypher
MATCH (a:Task)-[:TOUCHES]->(p:Path)<-[:TOUCHES]-(b:Task)
WHERE a.id < b.id AND a.status IN ['CLAIMED','RUNNING'] AND b.status IN ['CLAIMED','RUNNING']
RETURN p.path, a.id, b.id
```

That is a two-hop join the planner handles by degree, and it is the kind of
question a relational schema answers with an intersection over a join table.
`Path` carries no content — the repository graph owns `File`, symbols and
chunks; this label is a lightweight key that makes the conflict query local to
the workspace.

`payload` on `Event` is a STRING because `MAP` is not a field type either. Keep
it small; large blobs belong in `Artifact.uri`.

### 2.2 Edges

| Label | From → To | Fields | Purpose |
| --- | --- | --- | --- |
| `DEPENDS_ON` | Task → Task | `kind` STRING (`hard`/`soft`) | readiness |
| `ALTERNATIVE_OF` | Task → Task | `rank` INT32, `rationale` STRING | pivot |
| `SUPERSEDES` | Task → Task | `at` DATETIME | what replaced what |
| `PRODUCES` | Attempt → Artifact | — | provenance |
| `VERIFIES` | Task → Artifact | `result` STRING | evidence |
| `TOUCHES` | Task → Path | `mode` STRING | conflict detection |
| `DECIDED_ON` | Decision → Task | — | audit chain |
| `HAS_CHECKPOINT` | Workspace → Checkpoint | — | snapshot list |

Direction matters for cost. `DEPENDS_ON` points from the dependent to its
dependency, so checking "are my deps done" walks out-edges and promoting "who
waits on me" walks in-edges. Both are native adjacency lists.

### 2.3 Series

One series field, on `Workspace`, not on `Task`:

```cypher
CALL db.createSeriesField('Workspace', 'metrics',
  [{name:'tokens_in', type:'INT64'}, {name:'tokens_out', type:'INT64'},
   {name:'cost_micros', type:'INT64'}, {name:'tasks_done', type:'INT64'},
   {name:'tasks_failed', type:'INT64'}],
  {bucket_max_points: 1000})
```

Appended once a minute by the coordinator, in the same transaction as the
status changes it summarises. This is what series are for: one value per
timestamp, no revision needed, cheap range reads.

Resist the temptation to give every `Task` a series. Series are stored as
bucketed columns per element; 300 tasks × 5 measures is 300 small buckets for
data that is already available as `Task.tokens_in`. The run-level stream is the
thing you want to plot, and it is one bucket.

---

## 3. Identity

- Workspace graph names: `ws_<ulid>`, checkpoint graphs `cp_<ulid>_<seq>`,
  repository graphs `repo_<slug>`. Names are ≤ 64 bytes, cannot start with a
  digit, and allow ASCII name characters
  (`src/core/defs.h:136-183`), so the `ws_` prefix is doing real work.
- Vertex ids are application-generated ULIDs as STRING primary keys. Primary
  keys are unique by construction, which is what makes re-planning idempotent:
  writing the same task twice updates one vertex.
- Cloning copies the vid space along with the data. That is safe because the two
  graphs never share a transaction, and it is why ids should be strings anyway —
  a checkpoint that is opened read-only must still answer by the same ids the
  run used.

---

## 4. Hot statements and what they cost

Assumes the indexes in §2.1. Costs are stated as the access path, not as
milliseconds; §13 lists the measurements that would turn them into numbers.

**S1 — ready scan** (once per dispatch tick, per workspace)

```cypher
MATCH (t:Task) WHERE t.status = 'READY'
RETURN t.id, t.priority ORDER BY t.priority DESC LIMIT 32
```

Index scan on `status`, then a sort over the ready subset. At 300 tasks the
subset is small; if it ever grows past a few thousand, the sort is the cost and
a composite index on `(status, priority)` becomes worthwhile.

**S2 — claim** (once per dispatch, per task)

```cypher
MATCH (t:Task {id:$id})
WHERE t.status = 'READY' OR (t.status IN ['CLAIMED','RUNNING'] AND t.lease_until < $now)
SET t.status = 'CLAIMED', t.owner = $worker, t.lease_until = $now_plus_60s, t.updated_at = $now
RETURN t.id
```

Primary-key lookup plus one write. The `OR` branch lets a new coordinator take
over an expired lease without a separate reaper pass. Zero rows means lost race.

**S3 — promote** (once per completion)

```cypher
MATCH (d:Task {id:$done})<-[:DEPENDS_ON]-(t:Task)
WHERE t.status = 'PENDING'
  AND NOT EXISTS { MATCH (t)-[:DEPENDS_ON {kind:'hard'}]->(x:Task) WHERE x.status <> 'VERIFIED' }
SET t.status = 'READY', t.updated_at = $now
```

In-edge fan-out, bounded by the number of direct dependents, then each
dependent's out-degree. This is the one statement whose parser support is worth
verifying early: if the v2 front end rejects the `NOT EXISTS` subquery, rewrite
it as `OPTIONAL MATCH` plus a count and keep the same access path.

**S4 — lease sweep** (once a minute, per workspace)

```cypher
MATCH (t:Task) WHERE t.lease_until < $now AND t.status IN ['CLAIMED','RUNNING']
RETURN t.id, t.owner, t.attempt
```

Index scan on `lease_until`. Do not make this a global scan across workspaces;
the catalog does not know task state, by design.

**S5 — context bundle** (once per task start)

Two reads: the task plus its direct dependencies and their artifacts, then the
latest attempt per dependency. Both are primary-key or in-edge lookups. The
engine's `db.subgraph(vids)` does not help — it returns the induced subgraph
over the ids you pass and does not expand by depth
(`src/cypher/procedure/procedure.cpp:107-152`), so the closure is computed by
the client in one or two extra round trips.

**S6 — event replay** (recovery, audit)

```cypher
MATCH (e:Event) WHERE e.seq > $seq RETURN e.id, e.kind, e.payload ORDER BY e.seq LIMIT 500
```

Index range scan. Paginated by `seq`, which is why `seq` is indexed separately
from `id`.

**S7 — conflict check** — the two-hop query in §2.1, run when a task is claimed.

**S8 — catalog listing**

```cypher
MATCH (w:Workspace) WHERE w.status = 'active' RETURN w.id, w.owner, w.git_ref ORDER BY w.updated_at DESC LIMIT 50
```

Lives in the catalog graph, not the workspace graph. This is the query that
justifies the catalog's existence: `dbms.graph.listGraphs()` is O(N) per call
and returns only name and config (`docs/architecture/06` §6).

---

## 5. Transaction boundaries

A graph has one writer, so the boundary that matters is "which state changes
must land together", not "how do we avoid conflicts".

| Operation | One transaction? | Contents |
| --- | --- | --- |
| plan phase | per batch | N tasks + edges; one commit per 50 nodes |
| claim | yes | status, owner, lease |
| begin attempt | yes | `Attempt` vertex, `Task.status='RUNNING'`, `updated_at` |
| finish attempt | yes | `Attempt` fields, `Artifact` + `PRODUCES`, `Task` totals |
| verify | yes | `VERIFIES`, status, metric series append |
| pivot | yes | `Decision`, blocked subtree, `ALTERNATIVE_OF` promotion |
| checkpoint | **no** | graph clone is not transactional with the workspace write; §6.2 |
| catalog update | **no** | cross-graph; retried by the reconciler |

The checkpoint row is the one deliberate exception, and it is why checkpoints
carry a `status` field: a `PENDING` checkpoint that never became `READY` is a
graph to delete, and a `READY` checkpoint whose clone is missing is a catalog
entry to repair.

---

## 6. Checkpoint, branch, rollback

### 6.1 The protocol

A checkpoint is three artifacts bound by one record: a git commit, a cloned
graph, and the record itself.

1. Read the worktree's HEAD. This is the commit the graph is about to be a
   snapshot *of*, so it must be taken first; otherwise the checkpoint can claim
   a commit that the graph has not seen.
2. Commit `Checkpoint{seq, at, git_commit, status:'PENDING'}` to the workspace
   graph.
3. Clone the workspace graph to `cp_<ulid>_<seq>`. The clone is a consistent
   LMDB copy taken under a read transaction, so the workspace keeps serving
   writes while it happens.
4. Update the checkpoint to `status:'READY', graph_name, graph_epoch`.

Branch: clone again, this time to a new `ws_<ulid>`, set `parent` and
`fork_epoch`, add a `git worktree` at the same commit. The two workspaces are
now independent graphs and independent worktrees.

Rollback: point the workspace's `active_graph` at the checkpoint's graph name,
reset the worktree to the recorded commit, write a `Decision{kind:'rollback'}`.
The live workspace graph is left untouched as evidence.

### 6.2 Why pointer swap instead of restore

`LightningGraph::LoadSnapshot` exists and is used by Raft, but it carries an
assumption in its own comment: *"DB must have already been locked, this is the
only thread accessing this db"* (`src/core/lightning_graph.cpp:3299-3306`). It
closes the LMDB env, copies over `data.mdb`, and reopens. For an online
workspace with readers, that requires quiescing first: stop workers, wait for
leases to drain, evict the graph, restore, reopen. Every step is a place to
lose a transaction.

Pointer swap has none of those steps. The cost is one extra graph per rollback,
and the benefit is that rollback is a catalog write that either happened or did
not.

### 6.3 What clone actually requires

The engine has all the pieces:

- `GraphManager::Backup` already loops per graph and calls
  `g->Backup(graph_dir)` followed by `CloseGraph`
  (`src/db/graph_manager.cpp:292-316`); the per-graph copy is a call, not a
  subsystem.
- `CreateGraphWithData` registers a graph and copies an existing `data.mdb` into
  its directory (`src/db/graph_manager.cpp:106-130`), which is how Import V3
  attaches an offline-built database.
- `LightningGraph::GetCurrentVersion()` returns the LMDB transaction id, which
  is a per-graph monotonic epoch (`src/core/lightning_graph.cpp:3324-3327`).

There is one defect to fix before this works. `CreateGraphWithData` writes the
new graph's db secret, then **overwrites `data.mdb` with the source file**
(lines 117–127). The source file carries the source graph's secret, and
`OpenGraphInternal` compares that secret against the directory name and throws
`"DB corruptted."` on mismatch (`src/db/graph_manager.cpp:387`). The import path
survives this because a freshly built database has no secret yet: only
`CheckDbSecret` and `FlushDbSecret` write that key, and the importer does
neither, so the overwritten file is still servable and gets a secret on first
open. A clone of a live graph inherits the source's.

The fix is to flush the secret **after** the file copy, not before. Then the
same code path serves import and clone.

Two more implementation notes, both consequences of `Galaxy::CreateGraph`
holding `acl_lock_` and `graphs_lock_` write locks for the whole call
(`src/db/galaxy.cpp:222-250`):

- The byte copy must happen outside that region, or every request on the server
  stalls for the duration of a workspace copy. Stage the clone in a temp
  directory, then take the locks only to register it.
- Checkpoint cadence should be "every N completions or every 10 minutes",
  whichever comes first. Not per task.

---

## 7. Lifecycle and its costs

| Transition | Operation | Cost |
| --- | --- | --- |
| create workspace | clone `tpl_v<N>` (a schema-only graph) | one small file copy plus registration; plain empty-graph creation averages ~1.9 ms (9,999 in 18.6 s) |
| create workspace (no clone) | `dbms.graph.createGraph` + 16 label DDLs + ~5 index DDLs | ~21 DDL transactions, unmeasured, see §13 |
| open | lazy, on first request | ~1 ms *(measured)* |
| evict | idle timeout or LRU when open set is full | env close; data stays |
| checkpoint | clone to `cp_*` | one compact LMDB copy, size ≈ live bytes |
| archive | catalog status + drop checkpoint graphs beyond retention | `deleteGraph` waits for refs to drain |
| delete | `dbms.graph.deleteGraph` | catalog write + directory removal |

Use a template graph. Cloning `tpl_v3` gives a new workspace the full schema in
one copy, instead of twenty-odd DDL statements that each rewrite the graph's
schema catalog — and it makes schema versioning trivial, because the template's
name carries the version.

`max_open_graphs` defaults to 1000 and `graph_idle_timeout_s` to 900. With one
thread per open graph, the open set is a thread budget, not just a memory
budget. For a workspace-per-graph deployment, set `max_open_graphs` to the
number of concurrently active workspaces plus the catalog plus the pinned
repository graphs, and let idle workspaces go cold.

---

## 8. Capacity

Arithmetic from measured per-graph costs: ~0.7–1.5 MiB resident per open graph,
~150–200 B per catalog row, 1 thread and ~3 fds per open graph
(`docs/architecture/07`, `10`, `13`).

| Registered workspaces | Open (at 20%) | Catalog memory | Resident (open) | Threads | FDs |
| --- | --- | --- | --- | --- | --- |
| 100 | 20 | ~20 KB | 15–30 MiB | 20 | 60 |
| 1,000 | 200 | ~200 KB | 140–300 MiB | 200 | 600 |
| 10,000 | 500 (capped) | ~2 MB | 350–750 MiB | 500 | 1,500 |

Two caveats that the table hides:

- **Threads include one per open graph**, on top of the HTTP/RPC pools. The
  current test host is 2 vCPU; a 500-open-graph deployment wants a host sized
  for 600+ threads.
- **ACLs are O(users × graphs)** in memory (`docs/architecture/13` §4, item R6).
  Per-workspace graphs multiply that term. If the user count is more than a
  handful, give workspaces to a small set of service accounts rather than every
  human.

Checkpoints add graphs but not open ones. 5 auto checkpoints × 1,000 workspaces
is 5,000 extra registered graphs and 5,000 extra rows in the catalog — within
the measured range, but retention has to be enforced or the catalog listing
becomes the slow query.

---

## 9. Schema evolution

Schema is per graph, so a new field is a fan-out, not a migration script.

- `Workspace.schema_version` is written at creation from the template name.
- On open, the coordinator compares it with the code's supported floor. Behind:
  apply `db.alterLabelAddFields` for the missing fields, bump the version.
- Ahead (older code, newer graph): refuse to write, and say so. Silent
  acceptance is how a field gets dropped by a downgrade.
- A batch job walks the catalog weekly and migrates graphs older than the floor,
  so the lazy path handles the long tail instead of every open.

`ALTER` rewrites every affected record unless `fast_alter_schema` is set
(`docs/architecture/02` §6). With a few hundred tasks per workspace that is
acceptable; with hundreds of thousands it is not, which is another reason to
keep the workspace graph small and put the codebase in the repository graph.

---

## 10. Failure semantics

**Durability.** LMDB is opened with `MDB_NOSYNC` and `durable` defaults to
false (`docs/architecture/02` §4). A process crash loses nothing that reached
the page cache; a host loss can lose the last commits. `durable` is a
server-wide setting applied at open (`src/db/graph_manager.cpp:279`), and
`ModGraphActions` only supports `desc` and `max_size`
(`src/db/graph_manager.h:135-140`), so you cannot make one workspace durable and
another not. Decide per deployment, and if the answer is "durable", pay the WAL
thread and fsync for the whole server.

**Torn writes across systems.** The graph and git cannot commit together. The
convention that survives it: write `Attempt{status:'COMMITTING', base_commit}`
before touching git, confirm with the resulting SHA after, and on recovery
re-derive any `COMMITTING` attempt by asking git what happened. The graph is
never the authority on whether a commit exists.

**Checkpoint gaps.** A `PENDING` checkpoint means the clone may or may not
exist. The reconciler probes the catalog and either marks it `READY` or deletes
the orphan graph. Order the steps so the failure is always "checkpoint record
without graph", never "graph without record".

**Graph-level corruption.** `CheckDbSecret` catches a directory swapped under a
graph. It does not catch a half-written `data.mdb`, which is why the restore
path should never copy over a live file — clone into a new directory and switch
the pointer (§6.2).

**Catalog drift.** A workspace graph can exist without a catalog row after a
crash between the two writes. Weekly reconciliation: `dbms.graph.listGraphs()`
minus catalog rows. Cheap because it is O(N) once a week, not per request.

---

## 11. Engine deltas

Ordered by what the design needs first. None is large; two are wiring around
code that already exists.

| # | Change | Size | Why it is small |
| --- | --- | --- | --- |
| E1 | `dbms.graph.clone(src, dst)` | ~80 lines + one proto field | `Backup` and `CreateGraphWithData` both exist; the secret must be flushed after the copy, and the copy staged outside the global graph locks |
| E2 | per-graph snapshot/restore procedures | ~60 lines | `LightningGraph::Backup` and `LoadSnapshot` exist; restore needs `CloseGraph` to drain refs first |
| E3 | per-graph epoch in the response header | small | `GetCurrentVersion()` already returns the LMDB txn id; needs a read-txn variant and a wire field (`server_version` is the global Raft index, `src/server/state_machine.cpp:423`) |
| E4 | filter and page `dbms.graph.listGraphs` | small | it is O(N) today; with checkpoints N grows |
| E5 | catalog-side atomicity for clone registration | small | a clone that fails after registering leaves an empty graph; register last |

E1 is the one that changes what the product can claim. With it, "each workspace
is a graph" becomes "each workspace is a graph, and history is a row of frozen
graphs" — which is the design the use case actually wants, and it needs no
as-of query, no MVCC exposure, and no change to the on-disk format.

---

## 12. Rejected alternatives

**One graph per task.** 300 tasks per workspace means 300 environments to open,
evict and count threads against. At 0.7–1.5 MiB resident each, that is 200–450 MB
of open-set per workspace, plus 300 threads. Creation also costs 21 DDL
statements unless every task graph is cloned, at which point the graph count is
the problem instead.

**One graph for everything.** Simplest schema, no catalog, no cross-graph
problem. It also collapses all workspaces onto one writer, and makes rollback of
one workspace impossible without copying the whole database.

**Workspace as a subgraph of one project graph.** Keeps cross-workspace queries
easy, keeps schema single. Costs write isolation: every workspace waits behind
every other workspace's writer. Worth reconsidering if write rates stay under a
few hundred per second and rollback is handled some other way.

**A relational database plus git.** Honest option. Most of this schema is
relational; the graph earns its place in two queries: task/path conflict
detection and dependency closure. If those are the only graph-shaped queries,
a relational store is cheaper to operate while the engine's sharding and
per-graph snapshot story is unfinished.

---

## 13. Measurements that would change this design

1. **Create with schema.** 100 workspaces, each created by 21 DDL calls. Median
   and p95. If it exceeds ~100 ms, the template clone stops being an
   optimisation and becomes a requirement.
2. **Clone cost and stall.** Clone a 50 MB workspace while serving reads. How
   long is `graphs_lock_` held, and what is the p99 latency of an unrelated
   workspace during that window? This decides whether the copy must move out of
   the locked region in E1.
3. **Cold open with a repository graph.** Vector index rebuild is O(rows)
   (`src/core/index_manager.cpp:97-147`). A 20k-chunk repo graph is pinned, but
   measure the rebuild to know what pinning avoids.
4. **Promotion at fan-out.** One task with 300 dependents completing, four
   completions per second. p95 for S3.
5. **Checkpoint retention.** 1,000 workspaces × 5 checkpoints, then
   `dbms.graph.listGraphs()`. How long does the catalog call take, and does the
   open-set churn stay bounded?
6. **Durability cost.** The same write mix with `durable=true`. The WAL adds a
   thread per store and a 10 ms batch commit; measure whether the dispatch loop
   notices.
