# GraphFin 0.1.0-alpha — clean-tree gate evidence

These are the gate outputs produced on this development branch at source
commit `7aebd07b8fc5b938282784dd71d3ee173a124bf0`. That commit contains:

- `series.as_of` / `series_as_of` point-in-time reads
  (`SeriesStore::AsOf`, `Transaction::GetVertexSeriesAsOf`,
  `Transaction::GetEdgeSeriesAsOf`, Cypher builtin);
- the race-free `setup_sentinel()` fix in `test/integration/ha_util.py`, the
  bounded HA deadlines/RPC transport timeout (`set_rpc_timeout_ms` /
  `get_rpc_timeout_ms` in the Python client binding, per-request transport
  timeout in `RpcSingleClient`), the soak cleanup fix;
- the reconciliation of the 0.1.0-alpha release documents with `main`.

Both source trees were clean when the gates ran: every `manifest.json` records
`source.commit = 7aebd07b8fc5b938282784dd71d3ee173a124bf0` and
`source.dirty = {}`.

## Results

All gates recorded **zero failures and zero skipped tests**.

| Suite | arm64 | x86_64 |
| --- | --- | --- |
| `unit` (`merge-unit` filter, includes the new `AsOf` tests) | **126/126** | **126/126** |
| `smoke` | **4/4** | **4/4** |
| `clients` (`neo4j==4.4.6`) | **17/17** | **17/17** |
| `ha` | **2/2** | **2/2** |
| `ha-chaos` (`test_ha_chaos.py`) | **11/11** | **11/11** |
| `test_ha_util_deadline.py` | **10/10** | **10/10** |
| `AsOf` gtests + `TestCypherSuite` + `TestGqlSuite` | **7/7** | **7/7** |

## Environments

### arm64 (`arm64/`)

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
  ccache). The build and incremental review-fix rebuilds finished successfully.
  The exact `CMakeCache.txt` used by each gate is copied beside its manifest.
- Evidence directories: `arm64/unit-_9mrfmds`, `arm64/smoke-rngh1cqh`,
  `arm64/ha-j3shqzfx`, `arm64/clients-56ck1doo`; raw logs
  `arm64/ha-chaos.log` and `arm64/asof-golden.log`.

### x86_64 (`x86_64/`)

- Runner: `ci/merge/run.sh <suite>` (`ci/merge/run.py`), Docker image
  `tugraph/tugraph-compile-centos7:latest`
  (`sha256:c12b32921ea70265f3ca3a03343cd31553ef88afe5960b1805a683b91ce6d2f7`),
  `linux/amd64`, CentOS Linux 7.9, GCC 8.4.0, CMake 3.25.2, Python 3.6.9.
- Host: `pdfexe@192.168.31.98` (Ubuntu 24.04, x86_64, 4 CPUs, 8 GiB RAM).
- Clean from-source build with `qa/local/run.sh build`: `JOBS=2`,
  `BUILD_TYPE=RelWithDebInfo`, `BUILD_PROCEDURE=OFF`, `CLEAN=1`,
  `QA_SKIP_IMAGE_PIN=1` (the lock file pins the arm64 image; the x86_64 image
  is a fresh `tugraph/tugraph-compile-centos7:latest` pull). The clean build
  finished successfully (`REMOTE_BUILD_RC=0`), and the incremental rebuilds
  for the review-fix commits (including `liblgraph_client_python.so` and
  `liblgraph_client_cpp_rpc.so`) also finished successfully.
- Evidence directories: `x86_64/unit-7vzt091z`, `x86_64/smoke-ih4zl667`,
  `x86_64/ha-r9c8ehe4`, `x86_64/clients-djnil_qt`; raw logs
  `x86_64/ha-chaos.log` and `x86_64/asof-golden.log`.

### Common notes

- `MERGE_PYTHON_DEPS` supplied `neo4j==4.4.6` for the `clients` gate.
- `ha-chaos.log` contains the pytest output of `test_ha_util_deadline.py` and
  `test_ha_chaos.py`, which are not `ci/merge` suites; they were staged in
  `build/output` and run with
  `python3 -m pytest ... -v -p no:cacheprovider`. Their JUnit XML was written
  inside the container and is not archived. `asof-golden.log` contains the
  gtest output of the `AsOf` filter plus the Cypher/GQL golden suites.
- Every file in this directory is a byte-for-byte copy of the recorded gate
  output. `.gitattributes` sets `-whitespace -text` on `release/evidence/**`
  so raw logs and `CMakeCache.txt` keep their original bytes; each archived
  `CMakeCache.txt` has the `cmake_cache_sha256` recorded in its `manifest.json`.

## Reproduction

```bash
QA_COMPILE_IMAGE=tugraph/tugraph-compile-centos7:latest QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh unit
QA_COMPILE_IMAGE=tugraph/tugraph-compile-centos7:latest QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh smoke
QA_COMPILE_IMAGE=tugraph/tugraph-compile-centos7:latest QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh ha
MERGE_PYTHON_DEPS=/path/to/neo4j-4.4.6 \
  QA_COMPILE_IMAGE=tugraph/tugraph-compile-centos7:latest QA_SKIP_IMAGE_PIN=1 \
  MERGE_RESULTS=/tmp/graphfin-results bash ci/merge/run.sh clients
```

These results are evidence for the development changes only. They are not a
release approval: the remaining requirements (sanitizers, performance budgets,
24/72-hour soak, series-specific ACL matrix, product identity, packaging,
clean-install/backup-restore smoke, tag and publication) are listed in
[`RELEASE.md`](../../../RELEASE.md).
