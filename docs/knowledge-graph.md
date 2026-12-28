# GraphFin documentation knowledge graph

The usage guide (`docs/getting-started.md`) is stored in the running GraphFin
server as a dynamic, queryable knowledge graph. AI agents should treat the
`knowledge` graph as the source of truth for how to build, run, connect to and
verify GraphFin, instead of reading prose files and guessing which parts are
current.

| Setting | Value |
| --- | --- |
| Server | `http://127.0.0.1:7071` (REST), `127.0.0.1:9091` (RPC), `127.0.0.1:7687` (Bolt) |
| Graph | `knowledge` |
| Credentials | `admin` / `73@TuGraph` (inherited development account) |
| Source document | `docs/getting-started.md` (`doc:docs/getting-started.md`) |
| Source commit ingested | `9874e8d7e6d051ea7406c2da923584e5ac8a06d4` |
| Source SHA-256 | `3bb3213a2ea101c70eda5f2567d3fef6c690768ba4d47582065cc352bff9e2bc` |
| Ingestion tool | [`tools/knowledge_graph/ingest.py`](../tools/knowledge_graph/ingest.py) |
| Query helper | [`tools/knowledge_graph/agent_queries.py`](../tools/knowledge_graph/agent_queries.py) |

## What information is most beneficial to an AI agent

An agent needs more than a bag of text chunks. The graph is designed so each of
these questions has a direct, typed answer:

1. **What is the exact, current content?**
   Every heading becomes a `Section`; every paragraph, list item, table, note
   and fenced code block becomes an ordered `Chunk` holding the verbatim source
   text (raw Markdown, exact code, line range). Code is never paraphrased.
2. **What is the structure and reading order?**
   `Document -[:HAS_SECTION]-> Section -[:HAS_CHUNK]-> Chunk`, with `ord`,
   `level`, `parent_id`, `anchor`, `line_start` and `line_end`. An agent can
   traverse the outline or reconstruct any section in source order.
3. **What do the words refer to?**
   `Concept` nodes capture both curated domain terms (REST API, RPC, Bolt,
   Cypher, `series.as_of`, admin credentials, `durable`, ...) and verbatim
   inline-code tokens. `Chunk`/`Section -[:MENTIONS]-> Concept` lets an agent
   jump from a question ("how do I use Bolt?") to exact supporting chunks.
4. **Which live system pieces are involved?**
   `Service` nodes carry protocol, host, port, URL and role, and are linked
   with `DESCRIBES` edges. They are probed during ingestion, so the graph
   knows whether the documented endpoints are actually up.
5. **What are the hard constraints and caveats?**
   Normative sentences are lifted into `Fact` nodes with `kind`
   (`credential`, `constraint`, `config`, `caveat`, `api`, `persistence`) and
   `severity`, linked to their `Section` and `Concept`s. Examples: default
   credentials, loopback-only publication, `/data` persistence, `durable`
   default, non-idempotent demo schema, and the older pre-`series.as_of`
   runtime image.
6. **How trustworthy and fresh is this knowledge?**
   Every node carries provenance (`document_id`, `section_id`, `line_start`,
   `line_end`); the `Document` and each `Revision` record the git commit,
   SHA-256, size, timestamp and aggregate counts. `Document.metrics`,
   `Section.activity`, `Concept.signals`, `Service.health` and `Fact.validity`
   are native GraphFin time series (one point per ingestion run), so history
   and freshness are queryable with `series.latest`, `series.count`,
   `series.range` and `series.as_of`.
7. **What should an agent check before acting?**
   Read the current `Document`/`Revision` hash, look up `Fact` rows for the
   relevant `kind`, check `series.latest(Service, 'health')`, and then read the
   ordered chunks of the target `Section` before executing commands.

## Schema

### Vertex labels

| Label | Key properties | Series field (measures) |
| --- | --- | --- |
| `Document` | `id`, `title`, `path`, `kind`, `summary`, `commit`, `sha256`, `lines`, `bytes`, `ingested_at`, `entry_section`, `current_revision` | `metrics`: `words`, `sections`, `chunks`, `code_blocks`, `concepts`, `facts` (INT64) |
| `Revision` | `id`, `document_id`, `commit`, `sha256`, `ingested_at`, `bytes`, `lines`, `sections`, `chunks`, `code_blocks`, `concepts`, `facts`, `is_current` | — |
| `Section` | `id`, `document_id`, `title`, `level`, `ord`, `anchor`, `parent_id`, `line_start`, `line_end`, `word_count`, `summary`, `link_targets`, `is_current` | `activity`: `words`, `chunks`, `concepts` (INT64) |
| `Chunk` | `id`, `document_id`, `section_id`, `ord`, `kind` (`paragraph`/`bullet`/`table`/`note`/`code`), `language`, `text`, `line_start`, `line_end`, `words`, `is_current` | — |
| `Concept` | `id`, `name`, `aliases`, `category`, `description`, `documents`, `mentions`, `occurrences`, `first_section_id`, `is_curated` | `signals`: `mentions`, `occurrences` (INT64), `confidence` (DOUBLE) |
| `Service` | `id`, `name`, `protocol`, `host`, `port`, `role`, `container`, `url`, `last_up`, `last_latency_ms` | `health`: `up` (INT64), `latency_ms` (DOUBLE) |
| `Fact` | `id`, `document_id`, `section_id`, `chunk_id`, `statement`, `kind`, `severity`, `line_start`, `line_end`, `is_current` | `validity`: `valid` (INT64), `confidence` (DOUBLE) |

### Edge labels

| Edge | From → To | Meaning |
| --- | --- | --- |
| `HAS_SECTION` | `Document → Section` | section belongs to the document |
| `HAS_CHUNK` | `Section → Chunk` | ordered content block of the section |
| `HAS_REVISION` | `Document → Revision` | one vertex per distinct document SHA-256 |
| `HAS_FACT` | `Section → Fact` | fact was extracted from this section |
| `MENTIONS` | `Chunk` or `Section → Concept` | concept occurs in the text |
| `DESCRIBES` | `Chunk` or `Section → Service` | text talks about this live service |
| `ABOUT` | `Fact → Concept` | concepts occurring in the fact statement |

### ID conventions

- Document: `doc:<relative path>` (for example `doc:docs/getting-started.md`)
- Section: `sec:<doc-slug>:<ord:02>` (for example `sec:docs-getting-started-md:03`)
- Chunk: `chunk:<doc-slug>:<section ord:02>:<chunk ord:02>` or
  `code:<doc-slug>:<section ord:02>:<chunk ord:02>` for fenced code
- Revision: `rev:<doc-slug>:<sha256 first 12 chars>`
- Fact: `fact:<doc-slug>:<ord:02>`
- Concept: `concept:<curated slug>` or `concept:code:<token slug>`
- Service: `service:rest`, `service:rpc`, `service:bolt`

The IDs are stable across re-ingestion of the same document, so `MERGE` updates
the current nodes instead of duplicating them.

## Ingesting / refreshing the graph

From the repository root:

```bash
python3 tools/knowledge_graph/ingest.py \
  --host 127.0.0.1 --port 7071 \
  --graph knowledge \
  --file docs/getting-started.md \
  --out /tmp/knowledge_graph_report.json
```

Useful options:

- `--reset` deletes and recreates the graph first (fresh start).
- `--no-probe` skips the live TCP/HTTP probes of the three services.
- `--ts <epoch microseconds>` pins the observation timestamp.
- `--doc-id <id>` overrides the derived `doc:<path>` identifier.
- `--file` accepts any Markdown file; re-run with another file to add a second
  `Document` (concepts are shared by canonical name).

The script needs only the Python standard library and the running REST server.
On every run it:

1. Ensures the graph, seven vertex labels, seven edge labels, five series
   fields and seven indexes exist (existing DDL objects are treated as success).
2. Marks the document's previous `Section`, `Chunk`, `Fact` and `Revision`
   rows `is_current = 0`, then upserts the current rows with `is_current = 1`.
3. Appends one observation to each series with the run timestamp.

The report printed to stdout (and written by `--out`) is JSON. After two
ingestions of the current document it reported:

```json
{
  "graph": "knowledge",
  "document_id": "doc:docs/getting-started.md",
  "title": "Developer quick start",
  "source_path": "docs/getting-started.md",
  "source_commit": "9874e8d7e6d051ea7406c2da923584e5ac8a06d4",
  "source_sha256": "3bb3213a2ea101c70eda5f2567d3fef6c690768ba4d47582065cc352bff9e2bc",
  "source_bytes": 8973,
  "revision_id": "rev:docs-getting-started-md:3bb3213a2ea1",
  "timestamp_us": 1798469795774580,
  "ingested_at": "2026-12-28T14:56:35Z",
  "counts": {
    "sections": 8,
    "chunks": 38,
    "code_blocks": 12,
    "concepts": 47,
    "facts": 17,
    "services": 3
  },
  "facts_by_kind": {
    "api": 1,
    "caveat": 6,
    "config": 2,
    "constraint": 6,
    "credential": 1,
    "persistence": 1
  }
}
```

Stored element counts after the two runs:

```text
vertices: Concept 47, Chunk 38, Fact 17, Section 8, Service 3, Revision 1, Document 1
edges:    MENTIONS 210, HAS_CHUNK 38, DESCRIBES 31, ABOUT 30, HAS_FACT 17,
           HAS_SECTION 8, HAS_REVISION 1
```

## How an AI agent queries the graph

The helper `tools/knowledge_graph/agent_queries.py` runs the queries below and
prints JSON (`{"query", "cypher", "columns", "rows"}`). Any REST Cypher client
can run the same statements; collection cells stay JSON text over REST, so call
`json.loads` on `metrics`, `signals`, `health` values.

### 1. Document identity, freshness and latest metrics

```bash
python3 tools/knowledge_graph/agent_queries.py --query overview
```

```cypher
MATCH (d:Document)
RETURN d.id AS document, d.title AS title, d.path AS path, d.commit AS commit,
       d.sha256 AS sha256, series.count(d, 'metrics') AS snapshots,
       series.latest(d, 'metrics') AS metrics
```

Observed result (after the second ingestion):

```json
{
  "document": "doc:docs/getting-started.md",
  "title": "Developer quick start",
  "path": "docs/getting-started.md",
  "commit": "9874e8d7e6d051ea7406c2da923584e5ac8a06d4",
  "sha256": "3bb3213a2ea101c70eda5f2567d3fef6c690768ba4d47582065cc352bff9e2bc",
  "snapshots": 2,
  "metrics": "{\"chunks\":38,\"code_blocks\":12,\"concepts\":47,\"facts\":17,\"sections\":8,\"ts\":\"2026-12-28 14:56:35.774580\",\"words\":1300}"
}
```

### 2. Ordered section outline

```bash
python3 tools/knowledge_graph/agent_queries.py --query outline
```

```cypher
MATCH (d:Document)-[:HAS_SECTION]->(s:Section)
RETURN s.id AS id, s.ord AS ord, s.title AS title, s.level AS level,
       s.parent_id AS parent_id, s.line_start AS line_start, s.line_end AS line_end
ORDER BY s.ord
```

Observed result:

| ord | id | title | level | lines |
| ---: | --- | --- | ---: | --- |
| 1 | `sec:docs-getting-started-md:01` | Developer quick start | 1 | 1–5 |
| 2 | `sec:docs-getting-started-md:02` | Build once | 2 | 6–41 |
| 3 | `sec:docs-getting-started-md:03` | Start a local server | 2 | 42–90 |
| 4 | `sec:docs-getting-started-md:04` | Verify from the host (REST) | 2 | 91–125 |
| 5 | `sec:docs-getting-started-md:05` | Verify through RPC and Bolt | 2 | 126–152 |
| 6 | `sec:docs-getting-started-md:06` | Run the bundled examples | 2 | 153–173 |
| 7 | `sec:docs-getting-started-md:07` | Local runtime image instead of building | 2 | 174–182 |
| 8 | `sec:docs-getting-started-md:08` | Run merge gates without rebuilding | 2 | 183–215 |

All level-2 sections have `parent_id = "sec:docs-getting-started-md:01"`.

### 3. Read a section verbatim (ordered chunks)

```bash
python3 tools/knowledge_graph/agent_queries.py --query section \
  --section sec:docs-getting-started-md:03
```

```cypher
MATCH (s:Section {id: 'sec:docs-getting-started-md:03'})-[:HAS_CHUNK]->(c:Chunk)
WHERE c.is_current = 1
RETURN c.id AS id, c.ord AS ord, c.kind AS kind, c.language AS language,
       c.line_start AS line_start, c.line_end AS line_end, c.text AS text
ORDER BY c.ord
```

The example above returns 8 chunks in source order, alternating prose and code:
`paragraph` (lines 44–46), `table` (48–52), `paragraph` (54–55), `code` bash
(57–70, the `docker run` command), `paragraph` (72), `code` bash (74–77),
`paragraph` (79–82), `code` bash (84–89). Every `text` value is verbatim from
`docs/getting-started.md`.

### 4. Look up a concept and its supporting chunks

```bash
python3 tools/knowledge_graph/agent_queries.py --query concept --concept series.as_of
python3 tools/knowledge_graph/agent_queries.py --query evidence --concept series.as_of
```

```cypher
MATCH (k:Concept {name: 'series.as_of'})
RETURN k.name AS name, k.category AS category, k.description AS description,
       k.mentions AS mentions, k.occurrences AS occurrences,
       k.first_section_id AS first_section_id,
       series.latest(k, 'signals') AS signals
```

Observed result:

```json
{
  "name": "series.as_of",
  "category": "api",
  "description": "",
  "mentions": 2,
  "occurrences": 3,
  "first_section_id": "sec:docs-getting-started-md:06",
  "signals": "{\"confidence\":1.0,\"mentions\":2,\"occurrences\":3,\"ts\":\"2026-12-28 14:56:35.774580\"}"
}
```

The `evidence` query returns two current chunks that mention it:
`chunk:docs-getting-started-md:06:03` (lines 163–166, expected demo output) and
`chunk:docs-getting-started-md:07:01` (lines 176–182, the older
pre-`series.as_of` runtime image caveat).

### 5. Find runnable code for a concept

```bash
python3 tools/knowledge_graph/agent_queries.py --query code --concept lgraph_server
```

```cypher
MATCH (c:Chunk {kind: 'code'})-[:MENTIONS]->(k:Concept {name: 'lgraph_server'})
WHERE c.is_current = 1
RETURN c.section_id AS section_id, c.language AS language,
       c.line_start AS line_start, c.text AS code
ORDER BY c.line_start
```

Observed: two bash blocks — lines 33–36 (server-only rebuild command) and lines
57–70 (the `docker run` server start command), with the full code returned
verbatim.

### 6. Read the normative facts and caveats

```bash
python3 tools/knowledge_graph/agent_queries.py --query facts
```

```cypher
MATCH (f:Fact) WHERE f.is_current = 1
RETURN f.id AS id, f.kind AS kind, f.severity AS severity,
       f.statement AS statement, f.section_id AS section_id, f.line_start AS line_start
ORDER BY f.id
```

There are 17 current facts: 6 `caveat`, 6 `constraint`, 2 `config`, 1 `api`,
1 `credential`, 1 `persistence`. Key ones include:

- `credential` / warning: `Default credentials are admin / 73@TuGraph (the inherited development account).`
- `constraint` / critical: `Change them before exposing the service to anything but localhost.`
- `constraint` / critical: the server `publishes only on host loopback` and persists data in the named volume `graphfin-dev-data`.
- `config` / info: `durable` is off by default; add `--durable true` for immediate flush.
- `caveat` / warning: demo schema creation is not idempotent; re-running on the same volume fails on the existing label.
- `caveat` / warning: the older `graphfin/graphfin:0.1.0-alpha` image predates `series.as_of` and the HA setup fix.
- `api` / info: REST and Bolt return collection cells as JSON text; parse with `json.loads`.

### 7. Check live services and health history

```bash
python3 tools/knowledge_graph/agent_queries.py --query services
```

```cypher
MATCH (s:Service)
RETURN s.name AS name, s.protocol AS protocol, s.host AS host, s.port AS port,
       s.url AS url, s.role AS role, series.count(s, 'health') AS probes,
       series.latest(s, 'health') AS health
ORDER BY s.port
```

Observed result:

```json
[
  {
    "name": "REST API",
    "protocol": "HTTP",
    "host": "127.0.0.1",
    "port": 7071,
    "url": "http://127.0.0.1:7071",
    "role": "HTTP Cypher API, login, management",
    "probes": 2,
    "health": "{\"latency_ms\":0.7623749999999818,\"ts\":\"2026-12-28 14:56:35.774580\",\"up\":1}"
  },
  {
    "name": "Bolt",
    "protocol": "Bolt",
    "host": "127.0.0.1",
    "port": 7687,
    "url": "bolt://127.0.0.1:7687",
    "role": "Neo4j-driver compatible path (bolt_port)",
    "probes": 2,
    "health": "{\"latency_ms\":0.14370800000007566,\"ts\":\"2026-12-28 14:56:35.774580\",\"up\":1}"
  },
  {
    "name": "RPC",
    "protocol": "brpc",
    "host": "127.0.0.1",
    "port": 9091,
    "url": "127.0.0.1:9091",
    "role": "native Python/C++ client (enable_rpc)",
    "probes": 2,
    "health": "{\"latency_ms\":0.14079099999997347,\"ts\":\"2026-12-28 14:56:35.774580\",\"up\":1}"
  }
]
```

REST and Bolt probes are real network checks (the REST probe also runs
`RETURN 1`); RPC and Bolt use a TCP connect probe, so `up=1` means the port is
listening, not an application-level handshake. Use the corresponding client for
a full protocol check.

### 8. Most frequent concepts

```bash
python3 tools/knowledge_graph/agent_queries.py --query top-concepts
```

```cypher
MATCH (c:Concept)
RETURN c.name AS name, c.category AS category,
       c.mentions AS mentions, c.occurrences AS occurrences
ORDER BY c.occurrences DESC, c.name LIMIT 10
```

Observed top rows: `GraphFin` (product, 10 mentions / 26 occurrences), `Docker`
(tool, 6/13), `host loopback` (constraint, 8/13), `REST API` (interface,
7/10), `graphfin-dev` (container, 3/7), `neo4j==4.4.6` (client-library, 4/7),
`admin credentials` (credential, 5/6), `default` (identifier, 6/6),
`graphfin-dev-data` (storage, 5/6), `127.0.0.1:7071`
(address-or-version, 4/5).

### 9. Ad-hoc Cypher

```bash
python3 tools/knowledge_graph/agent_queries.py \
  --script "MATCH (n) RETURN labels(n) AS label, count(n) AS c ORDER BY c DESC"
```

## Dynamic history

Re-running the ingestion appends a point instead of overwriting history:

- `series.count(d, 'metrics')` was `2` after two runs, and
  `series.latest(d, 'metrics')` returned the second run's point.
- `series.range(d, 'metrics', 0, 9223372036854775807)` returns all observations.
- `series.as_of(d, 'metrics', <microsecond cutoff>)` returns the newest
  observation at or before a cutoff.
- If the source file changes, the `Revision` id changes (first 12 hex chars of
  the SHA-256), a new `Revision` vertex is linked via `HAS_REVISION`, and the
  previous revision remains with `is_current = 0`.

Example history query:

```cypher
MATCH (d:Document {id: 'doc:docs/getting-started.md'})
RETURN series.count(d, 'metrics') AS snapshots,
       series.range(d, 'metrics', 0, 9223372036854775807) AS history
```

## Limits and practical notes

- Only `docs/getting-started.md` is ingested in this graph so far. The tool
  accepts other Markdown files via `--file` / `--doc-id`; each becomes another
  `Document` sharing the same `Concept` namespace.
- Extraction heuristics are deterministic and explainable: facts are matched
  from `FACT_PATTERNS`, curated concepts from `CURATED_CONCEPTS`, and remaining
  concepts from inline-code spans. The verbatim `Chunk.text` and line ranges
  are always the authoritative fallback if an extraction is incomplete.
- The graph is fresh only as of the last ingestion. Check `Document.sha256` and
  `Revision` before trusting it, and re-run the ingestion command after the
  document changes.
- This is a development knowledge graph, not release qualification; see
  `RELEASE.md` for release status.
