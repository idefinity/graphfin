# Point-in-time company state: database design

Scope: a data model and query surface for reading a company **as it was at a
given time** — leadership, wording, and reported figures changing on separate
clocks. The business motivation is annual-report analysis: several years of one
company's filings live in one graph, and the reader asks what changed between
two dates, including the words the company used for the same thing.

Status: the core primitive is implemented: `SeriesStore::AsOf`,
`Transaction::GetVertexSeriesAsOf`, `Transaction::GetEdgeSeriesAsOf` and
`series.as_of` (alias `series_as_of`). The financial demo compares `as_of`
with `latest`. The leadership demo in §7, packaging and release qualification
remain open. This document does not commit a release.

---

## 0. What the current engine gives us, and what it does not

The series API directly serves the two numeric read shapes below.

| Question | Read shape | Today |
| --- | --- | --- |
| Revenue went from A to B | value at two timestamps | served by `series.at` |
| CEO was Alice, then Bob | last value **at or before** t | `series.as_of` on holder IDs (§3.1) |
| "客户" became "用户" | last value at or before t, text-valued | use term IDs (§3.3); no text measures |

The key operation is **as-of**, the newest observation with `ts <= t`.

Three facts constrain the design, all verified in source:

1. **A floor lookup already exists.** `SeriesStore::FindBucketFloor`
   (`src/core/series_store.cpp:437`) returns the last bucket whose start is
   `<= ts`. `Latest` reuses it (`series_store.cpp:801`). An as-of read needs
   one O(log n) floor lookup and at most one bucket decode.
2. **The bucket layout already supports it.** Buckets are ordered by
   `first_ts`, timestamps inside a bucket are sorted, and `DecodeBucket`
   (`series_store.cpp:335`) materialises them. Nothing in the on-disk format has
   to change for a numeric as-of read.
3. **Text is not storable in a series.** `MeasureType` is only `DOUBLE` and
   `INT64` (`src/core/series_types.h:34`), and DDL rejects every other type.
   Wording cannot be a measure without changing the codec.

A fourth fact decides what we expose, not how we store it: `series.latest`
ignores its caller's time entirely. It reads the last bucket of the field
(`series_store.cpp:801-819`). Using it to answer "who was CEO in June" returns
the *current* CEO — a look-ahead leak. `product.md:87` already warns that
timestamped series alone cannot prevent this. The API has to make the safe read
the easy one.

---

## 1. Design goals

1. Answer "state at t" in one seek plus one decode, for vertices and edges.
2. Make the look-ahead-safe read the default; make unsafe reads hard to reach.
3. Cover numeric state (figures, holder IDs, counts) without a storage change.
4. Give wording a path without pretending text is a number.
5. Keep the two-date comparison a first-class shape, not N hand-written joins.
6. Leave the door open for revision time (knowledge-time) in roadmap item 6.

Non-goals: full bitemporal semantics now; text/vector search; changing the
bucket format; entity resolution from raw PDFs. Those are separate milestones.

---

## 2. The core primitive: `series.as_of`

### 2.1 Storage layer

`SeriesStore` exposes this method alongside `Latest`:

```
bool AsOf(KvTransaction& txn, const ElementKey& elem, uint16_t field_id,
          int64_t t, const std::vector<MeasureColumn>& columns, Point* out) const;
```

Implementation reuses what is already there:

1. `FindBucketFloor(txn, prefix, t, &key, &found)`.
2. If there is no floor, leave `out` empty. No point qualifies.
3. Decode the bucket, then use `std::upper_bound` on its sorted `timestamps`
   to find the last entry `<= t` (`series_store.cpp:863-866`).

Cost: one floor lookup and at most one bucket decode, independent of how many
points follow `t`. The floor bucket's first point already satisfies `ts <= t`.

Return contract: an empty `Point` when the field has no point at or before `t`.
This is distinct from a null point at a real timestamp. The caller must be able
to tell "nothing known yet" from "known to be empty", so as-of on an empty
window returns a missing point, never a synthetic zero.

### 2.2 Transaction layer

The transaction methods mirror the existing pair in `transaction.h`:

```
bool GetVertexSeriesAsOf(VertexId id, const std::string& field,
                         int64_t t, series::Point* point);
bool GetEdgeSeriesAsOf(const EdgeUid& uid, const std::string& field,
                       int64_t t, series::Point* point);
```

Both resolve the field name to a field id exactly as `GetVertexSeriesRange`
does (`transaction.cpp:1703`) and delegate to `SeriesStore::AsOf`.

### 2.3 Cypher surface

Both forms are registered in `arithmetic_expression.h` with the underscore
alias `series_as_of` for GQL:

```cypher
series.as_of(element, field, t)      // point at or before t
series.as_of(element, field, t, measure) // scalar form
```

`t` accepts DATETIME or INT64 microseconds, bounds inclusive, matching the
other series functions. Return shape: the same map as `series.at`
(`PointToMap` in `arithmetic_expression.cpp`) so clients reuse one decoder.
The scalar form returns the named measure of the same point, including null.
Both forms return null for an empty window (see
[client contracts](../architecture/09-series-client-contracts.md) §3).

`series.latest` remains useful for dashboards: it returns the current value
and ignores any as-of time. The financial demo shows both reads together.

### 2.4 Why not `range(min, t)` and take the last

That workaround is correct, but its cost grows with every
point in the window: `Range` walks every bucket from `FindScanStart` and
decodes each one (`series_store.cpp:743-757`). `Count` has a header-only fast
path for whole buckets (`:786-790`); `Range` does not. For a leader who changed
twice the difference is invisible; for a decade of quarterly figures times
twenty fields times two comparison dates it is the whole query. `as_of` makes
the common case constant.

---

## 3. Data model for the business questions

### 3.1 Leadership: one role, one series, not one edge per person

```
(r:Role {id:'ACME-CEO', company:'ACME'})
   series holder: [{ts:Jan8,  person:1001},   // Alice
                   {ts:Jul1,  person:1002}]   // Bob
(p:Person {id:1001, name:'Alice'})
```

Query at 20 Jan:

```cypher
MATCH (r:Role {id:'ACME-CEO'})
WITH series.as_of(r, 'holder', datetime('2024-01-20 00:00:00')) AS p
MATCH (person:Person {id:p.person})
RETURN person.name
```

The alternative — one `CEO` edge per person, each with an active flag — needs a
traversal of every historical holder plus one read per edge to find the one
whose flag is on. That is O(number of holders) reads for a question that has
one answer. One role slot with an append-only holder series is O(1) reads. A
holder change is one append, which is also cheaper than writing a 0 to one edge
and a 1 to another in the same transaction.

`person` is INT64 because series cannot hold STRING. The name lives on the
`Person` vertex and is joined after the as-of read. This is the pattern for
every state whose value is an entity: store the identity, resolve the label.

### 3.2 Reported figures: numeric series on the entity or the segment

```cypher
CALL db.createSeriesField('Segment','financials',
  [{name:'revenue',type:'INT64'}, {name:'headcount',type:'INT64'}], {}) YIELD field RETURN field;
```

Use INT64 scaled units (cents, or thousandths) for money. `DOUBLE` is
available, but the [data contracts](../product.md#data-contracts) leave
exact fixed-scale quantities to application convention. Apply that convention
deliberately for annual reports. Two-date comparison reads each measure with
`series.as_of` at both dates.

### 3.3 Wording: keep the text out of the series

`series.as_of` solves "which word was current", not "store a word". Two viable
shapes, both honest about the STRING limit:

**A. Term vertices plus a state series on the concept** (recommended for a
small, curated vocabulary). Each wording is a `Term` vertex. A concept owns a
series whose INT64 value is the current term's id, using the same pattern as
leadership. The concept-uses-term relationship carries an optional INT64 weight
as a measure, so a transition year can record that both words were in use:

```cypher
(c:Concept {id:'customer_base'})
  series term:    [{ts:2019, term:2001}, {ts:2021, term:2002}]  // 客户 -> 用户
  series weight:  [{ts:2020, customer:40, user:60}]             // overlap
```

**B. Ordinary STRING property plus revisions** (for whole passages). Text as
an ordinary property is queryable and indexable, but a property holds only the
current value; `product.md:87` is explicit. Keeping prior passages requires a
new vertex per revision with a `valid_from`, which is the manual form of
roadmap item 6. Defer this until revision semantics exist.

Neither shape delivers "find concepts whose wording changed in 2020" without a
scan, because series values are not indexed and `db.addEdgeIndex` only covers
ordinary properties (`docs/en-US/source/8.query/1.cypher.md:1726`). That query
belongs in a derived table built at ingest time, not in a hot Cypher path.

### 3.4 Two-date comparison as one query

A comparison is two as-of reads per field, aligned on the same element. Wrap
them so the application issues one request and gets one row per field:

```cypher
MATCH (s:Segment {id:'ACME-cloud'})
WITH s,
     series.as_of(s,'financials', $t0, 'revenue') AS rev0,
     series.as_of(s,'financials', $t1, 'revenue') AS rev1
RETURN rev1 - rev0 AS delta
```

No new aggregate is required; the existing arithmetic operators work on the
scalar form of `as_of`. A multi-field "what changed" view is a `UNION` over
this shape, or an application-side join of one row per field. Resist adding a
`compare(element, field, t0, t1)` procedure until the two-read form proves too
verbose in practice — it would bake a presentation shape into the engine.

---

## 4. Timeline semantics

| Rule | Decision | Reason |
| --- | --- | --- |
| Boundary | `ts <= t`, inclusive | matches existing inclusive series bounds |
| Missing window | null point, never zero | "unknown yet" differs from "zero" |
| Timestamp basis | microseconds, no timezone | matches client contracts §2; application picks the basis |
| Tie at same ts | last write wins, as today | `series.append` already overwrites (`series_store.cpp:589`) |
| Backfill | `append_batch`, last-wins within batch | order-independent layout (contracts §5) |
| Clock choice | report period, not filing date | validity time, not knowledge time; see §6 |

One rule matters more than the rest: a change recorded at `Jan 8` means "from
Jan 8 onward". The consumer must not need a second flag to express that. A
step is encoded by the absence of another point, and `as_of` is what decodes
it.

---

## 5. Failure and consistency notes

- A holder change is one append to one field, so it is atomic inside the
  graph transaction without any cross-edge coordination.
- A correction is a second write at the same or an earlier timestamp. It
  overwrites in place. There is no history of the correction itself; that is
  the revision feature, out of scope here.
- Retry rules from client contracts §4 still apply: replay is
  safe only under an ordered exclusive writer. A stale replay of a leadership
  point restores the old holder silently. Concurrent ingestion must use
  `series.update_cas` with expectations.
- `as_of` is a read and inherits the graph's transaction snapshot. Two as-of
  reads inside one Cypher query see one snapshot; two separate requests may
  straddle a write. The comparison query in §3.4 deliberately keeps both reads
  in one statement.

---

## 6. Relationship to the roadmap

| Roadmap item | This design's position |
| --- | --- |
| Item 3 — as-of access | `series.as_of` is the minimal slice; implements its "bounded reads/as-of access" with a constant-cost primitive instead of a bounded range |
| Item 6 — validity/knowledge time | §3 uses validity time only. Revision history, `valid_from`/`valid_to` edge selection and "what was known at the time" stay in item 6 |
| Item 7 — derived results | wording-change tables and comparison rollups belong here |

The design deliberately does not pull item 6 forward. Adding as-of now makes
the common case correct and fast; knowledge-time can later be layered on a
second timestamp without changing the numeric codec.

One capability correction worth recording: full-text and vector indexes exist
in source (`src/core/index_manager.cpp`, `src/core/full_text_index.cpp`) but
`ENABLE_FULLTEXT_INDEX` defaults to OFF (`Options.cmake:94`). A build can turn
them on; that is a separate decision from this design.

---

## 7. Delivery order

1. `SeriesStore::AsOf` with unit goldens: empty field, point before t, point at
   t, point after t only, bucket boundary, bucket with null measures.
2. Transaction methods for vertex and edge, delegated to `AsOf`.
3. Cypher `series.as_of` with the existing registration and error catalog, plus
   REST/Bolt golden tests reusing `qa` fixtures.
4. Show `as_of` alongside `latest` in `demo/SeriesFinancial` and add a leadership
   demo that queries 20 Jan and 1 Jun against one role slot.
5. Documentation: wire contract §capabilities, `product.md` boundary table,
   and this document's status line.
6. Only then consider a STRING measure or revision storage, if §3.3 shape B is
   demanded by real filings.

---

## 8. Open questions

- Should a future client expose a typed "no observation" marker? The wire
  contract returns null for an empty window.
- Does the comparison view belong in Cypher or in a client SDK? Recommended:
  client SDK, so the engine keeps one primitive and applications own the
  presentation shape.
- For wording, is a curated term vocabulary acceptable, or must arbitrary
  passages be searchable? The answer decides whether §3.3 shape B and the
  full-text build flag enter scope.
- Is validity time enough for the first release, or do filings amended months
  later require knowledge time on day one? This is the question that pulls
  roadmap item 6 forward.
