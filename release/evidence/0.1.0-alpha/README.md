# GraphFin 0.1.0-alpha — clean-tree gate evidence

These are the gate outputs produced on the development branch at commit
`96369ed10fd0510c9acf9b56626075a3dcff5697`
(`docs(release): reconcile 0.1.0-alpha status with main`), which contains:

- `series.as_of` / `series_as_of` point-in-time reads
  (`SeriesStore::AsOf`, `Transaction::GetVertexSeriesAsOf`,
  `Transaction::GetEdgeSeriesAsOf`, Cypher builtin);
- the race-free `setup_sentinel()` fix in `test/integration/ha_util.py`;
- the reconciliation of the 0.1.0-alpha release documents with `main`.

The source tree was clean when the gates ran: every `manifest.json` records
`source.commit = 96369ed10fd0510c9acf9b56626075a3dcff5697` and
`source.dirty = {}`.

## Environment

- Runner: `ci/merge/run.sh <suite>` (`ci/merge/run.py`), Docker image
  `graphfin-compile-arm64:tools`
  (`sha256:7eb2a3d05d32659190b5f696a4e103e29fbb0c8d0efaeb3aad3b88a83b8481be`),
  `linux/arm64`, CentOS Linux 7.9.2009, GCC 8.4.0, Python 3.6.9.
- `QA_SKIP_IMAGE_PIN=1` was set: the image is **not** the
  `qa/local/images.lock` baseline image (`graphfin-compile-arm64:local`,
  `sha256:2350a9a1…`). Results are therefore not comparable to that pinned
  baseline.
- Build: CMake `RelWithDebInfo`, `BUILD_PROCEDURE=OFF`, `WITH_TESTS=ON`,
  `ENABLE_BUILD_ON_AARCH64=ON`, Ninja generator, generated from the `main`
  tree plus opt-in build-speed settings in the build tree (PCH, gold linker,
  ccache). The exact `CMakeCache.txt` used by each gate is copied beside its
  manifest.
- Every file in this directory is a byte-for-byte copy of the recorded gate
  output. `.gitattributes` disables whitespace checks for
  `release/evidence/**` so raw logs and `CMakeCache.txt` keep their original
  bytes; each archived `CMakeCache.txt` has the `cmake_cache_sha256` recorded
  in its `manifest.json`.
- Client driver: `neo4j==4.4.6` passed through `MERGE_PYTHON_DEPS`.
- HA chaos (`test/integration/test_ha_chaos.py`) is not a `ci/merge` suite; it
  was run with `python3 -m pytest test_ha_chaos.py -v -p no:cacheprovider`
  inside the same image with the repo mounted at `/workspace` and its tests
  staged in `build/output`. The raw pytest log is kept; its JUnit XML was
  written to the container's `/tmp` and is not included.

## Results

| Suite | Directory | Status | Passed / Failed / Skipped |
| --- | --- | --- | --- |
| unit (`merge-unit` filter) | [`unit-d4bl5g1k`](unit-d4bl5g1k/manifest.json) | PASSED | 125 / 0 / 0 |
| smoke | [`smoke-28kc8gfl`](smoke-28kc8gfl/manifest.json) | PASSED | 4 / 0 / 0 |
| clients (`neo4j==4.4.6`) | [`clients-6nelqg0z`](clients-6nelqg0z/manifest.json) | PASSED | 17 / 0 / 0 |
| ha | [`ha-m1j1n4hj`](ha-m1j1n4hj/manifest.json) | PASSED | 2 / 0 / 0 |
| ha-chaos | [`ha-chaos.log`](ha-chaos.log) | 11 passed | 11 / 0 / 0 |

The `unit` gate is the `merge-unit` gtest filter (a subset of `unit_test`); it
includes the four new `TestSeriesStore.AsOf*` / `TestSeriesTransaction.AsOf*`
tests. The `clients` gate includes the new
`test_timeseries.py::test_as_of_vertex_and_edge_wire` test. The
`TestQuery.TestCypherSuite` and `TestQuery.TestGqlSuite` golden suites were
also run against the same binaries (rc 0, 2/2 passed).

## Reproduction

```bash
QA_COMPILE_IMAGE=graphfin-compile-arm64:tools QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh unit
QA_COMPILE_IMAGE=graphfin-compile-arm64:tools QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh smoke
QA_COMPILE_IMAGE=graphfin-compile-arm64:tools QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh ha
MERGE_PYTHON_DEPS=/path/to/neo4j-4.4.6 \
  QA_COMPILE_IMAGE=graphfin-compile-arm64:tools QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh clients
```

These results are evidence for the development changes only. They are not a
release approval: the remaining requirements (sanitizers, performance budgets,
24/72-hour soak, series-specific ACL matrix, product identity, packaging,
clean-install/backup-restore smoke, tag and publication) are listed in
[`RELEASE.md`](../../../RELEASE.md).
