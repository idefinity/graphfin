# 15 — GraphFin Embedded (M0 feasibility)

GraphFin Embedded is the in-process, server-free profile of GraphFin: a library
that opens a local database and runs Cypher over the graph and native series
without starting a daemon, REST/RPC/Bolt listener, HA or sharding component.

This document records the M0 feasibility slice. It is **not** a release
qualification and does not define the final stable ABI.

## Public surface

Header: [`include/graphfin/graphfin.h`](../../include/graphfin/graphfin.h)

```cpp
namespace graphfin {

struct OpenOptions {
    bool durable = true;              // WAL + durable writes
    bool create_if_not_exist = true;
};

class Database {
 public:
    static Database Open(const std::string& path);
    static Database Open(const std::string& path, const OpenOptions& options);
    lgraph_api::Result Query(const std::string& statement);
    void Exec(const std::string& statement);
    static std::string EngineVersion();  // e.g. "4.5.2" (TuGraph compatibility)
};

}
```

- `Open` creates the directory if it does not exist and opens the single
  `default` graph lazily. It runs as the local admin identity without a
  password; no user/role setup is required.
- `Query` runs one Cypher statement in its own transaction and returns the
  engine's `lgraph_api::Result` (`Header()`, `Size()`, `At()`, `Dump()`).
  Errors are thrown as `lgraph_api::LgraphException` subclasses.
- `Exec` runs one statement and discards the result.
- Plugins are not loaded (`load_plugins=false`), optimistic transactions are
  off, and the caller may choose `durable` (default true).

### Supported and unsupported behaviour in this slice

- One owning process per database directory; handles must not be inherited
  across `fork()`. One statement is one transaction (multi-statement Cypher
  transactions are not implemented yet).
- Results are fully materialized (`lgraph_api::Result`), not streamed.
- `dbms.ha.clusterInfo` and `db.monitor.tuGraphInfo` stay registered and fail
  with `InputError: Cannot be called in embedded mode.`
- Server-only procedures that need the server library are not registered in
  the embedded profile: `dbms.takeSnapshot`, `dbms.listBackupFiles`,
  `db.importor.*`, `db.bolt.*`, `dbms.security.isDefaultUserPassword`.
- Vector indexes are still compiled and linked in this slice; full-text is off
  by default (`ENABLE_FULLTEXT_INDEX=OFF`).
- No C ABI, Python wheel, backup API, sanitizer or long-soak qualification yet.

## Build profile

Configure with `-DGRAPH_FIN_EMBEDDED=ON`:

- The top-level `CMakeLists.txt` adds only `deps/geax-front-end` and `src`;
  `toolkits`, `release`, `learn`, `procedures` and the server `test/` tree are
  skipped.
- `src/CMakeLists.txt` builds only `lgraph`, `lgraph_cypher_lib`, and
  `graphfin_embedded`; it skips the Python API, `lgraph_server_lib`,
  `lgraph_server`, Bolt, REST/RPC servers, clients, Cython and install rules
  for those components.
- `src/BuildCypherLib.cmake` excludes `procedure_bolt.cpp`,
  `procedure_import.cpp`, and `procedure_import_v3.cpp`, defines
  `LGRAPH_EMBEDDED`, and does not link `lgraph_server_lib`.
- Under `LGRAPH_EMBEDDED`, the Bolt result-streaming branches in the Cypher
  scheduler/execution plan/result ops are compiled out, and server-only
  procedure entries are omitted from `global_procedures`.
- `src/BuildGraphFinEmbedded.cmake` builds `libgraphfin.so` and, when
  `WITH_TESTS=ON`, the `graphfin_embedded_smoke` executable from
  `test/graphfin_embedded_smoke.cpp`.

## Smoke test

```bash
# Configure an embedded build tree and build the smoke test:
cmake .. -DOURSYSTEM=centos7 -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DBUILD_PROCEDURE=OFF -DWITH_TESTS=ON -DENABLE_BUILD_ON_AARCH64=ON \
  -DGRAPH_FIN_EMBEDDED=ON
make -j2 graphfin_embedded_smoke

# Run inside the compile image (it has the runtime libraries):
cd build/output && ./graphfin_embedded_smoke
```

The smoke test checks `RETURN 1`, graph+series DDL and `series.append_batch`,
`series.as_of` map/scalar/miss, persistence across close/reopen, a missing
database without `create_if_not_exist`, invalid Cypher followed by a successful
query, and clean errors for server-only procedures.

### M0 verification record

**arm64** (`graphfin-compile-arm64:tools`, CentOS 7.9, GCC 8.4.0, incremental
build tree):

- `ninja -j 4 graphfin_embedded_smoke` built `libgraphfin.so` and
  `graphfin_embedded_smoke`; `./graphfin_embedded_smoke` exited 0 with
  `graphfin_embedded_smoke: ALL PASSED` (13 checks) and
  `EngineVersion=4.5.2`.
- `libgraphfin.so`: 260,128,472 bytes unstripped, 23,003,608 bytes stripped
  (text 22,153,059 bytes). Direct `DT_NEEDED` entries: `liblgraph.so`,
  `libvsag.so`, `libgomp.so.1`, `libopenblas.so.0`, `libz.so.1`,
  `libm.so.6`, `libc.so.6`, `libpthread.so.0`, `libdl.so.2`, `librt.so.1`.
  No `bolt::` or `lgraph::StateMachine` undefined symbols remain.
- `DESTDIR=... cmake --install .` installed `lib64/lgraph/libgraphfin.so`,
  `lib64/lgraph/liblgraph.so` and `include/graphfin/graphfin.h`.
- A default (server) configure with `GRAPH_FIN_EMBEDDED=OFF` still configures
  successfully.

**x86_64** (clean configure and build from the committed source, upstream
`tugraph/tugraph-compile-centos7:latest` image with GCC 8.4.0 and CMake
3.25.2):

```bash
cmake .. -DOURSYSTEM=centos7 -DCMAKE_BUILD_TYPE=RelWithDebInfo \
  -DBUILD_PROCEDURE=OFF -DWITH_TESTS=ON -DENABLE_PYTHON_PLUGIN=OFF \
  -DGRAPH_FIN_EMBEDDED=ON
make -j2 graphfin_embedded_smoke
```

`graphfin_embedded_smoke` exited 0 with `ALL PASSED`; the stripped
`libgraphfin.so` is 23,567,520 bytes. `ldd` shows only the same core runtime
libraries plus `libquadmath.so.0` (transitive from OpenBLAS/gfortran).

Caveats: neither build used the pinned arm64 `qa/local/images.lock` baseline
(`QA_SKIP_IMAGE_PIN=1` for the arm64 development image). No macOS or Windows
build, sanitizer run, or CI job for the embedded profile exists yet.

## Known gaps before calling this a product

The critical design review identified these blockers, in order:

1. Durability hardening: checked `SyncFile`/`fsync()` results, WAL rotation and
   replay invariants, failed-commit handle consumption, exception-safe
   transaction cleanup, configuration precedence, duplicate opens/fork,
   graph-cache data race.
2. A versioned, typed C ABI and Python package (no JSON-only primary API,
   explicit error codes and ownership, symbol allowlist).
3. Transaction-bound embedded query is not supported by the current execution
   engine (a statement owns its transaction); explicit native graph/series
   transactions need a public API.
4. Series operations are not in `lgraph_api::Transaction` yet; native series
   access from the public API is pending.
5. `DecodeBucket`/procedure capability policy, backup manifest/validation,
   reduced-feature store detection, sanitizers, performance budgets, 24/72-hour
   soak, packaging and cross-platform qualification.
6. Dependency and symbol cleanup: `libgraphfin.so` still links `cpprest` for
   JSON helpers used by `procedure.cpp`, still links `libvsag.so`/OpenBLAS/faiss
   (vector indexes are not optional yet), and still exports internal Cypher
   symbols (no visibility allowlist or version script yet).

See `RELEASE.md` for the release qualification record and `docs/roadmap.md`
for the series/embedded roadmap.
