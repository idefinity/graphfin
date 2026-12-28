# Developer quick start

This builds the fork locally. Published TuGraph runtime images do not contain
GraphFin's merged changes. No public GraphFin runtime image is assumed here.

## Build once

Clone this repository with its submodules. On the documented arm64 development
host, provision the pinned compile image using
[the environment instructions](../qa/local/env/README.md). Other architectures
need their own compatible toolchain and evidence; an image-ID override is not
equivalent to reproducing the pinned arm64 environment.

```bash
git clone --recursive https://github.com/idefinity/graphfin.git
cd graphfin
bash qa/local/doctor.sh
CLEAN=0 JOBS=2 BUILD_TYPE=RelWithDebInfo bash qa/local/run.sh build
```

`CLEAN=0` retains objects. A new checkout still needs its first complete build.
Shared-header changes can rebuild many dependents. `JOBS=2` is intentional for
the ~8 GiB baseline Docker VM; do not increase it without a memory budget.

If the local compile image has a different tag (for example the low-memory
`graphfin-compile-arm64:tools` used on some development hosts), export
`QA_COMPILE_IMAGE=<image>` and `QA_SKIP_IMAGE_PIN=1` for the build and QA
commands. That skips the image-ID check and is **not** the pinned baseline; the
recorded runs in `qa/local/images.lock` use `graphfin-compile-arm64:local`.

For a server-only development change, use the configured build's existing target:

```bash
bash -c 'source qa/local/container.sh
qa_run_compile cmake --build /workspace/build --target lgraph_server --parallel 2'
```

Run only one build against a build directory. A gtest filter selects executed
tests; it does not create a smaller test executable. Reserve clean builds for
toolchain/configuration changes and final release qualification.

## Start a local server

This runs `lgraph_server` from the compile image as a development runtime,
persists database files in the named volume `graphfin-dev-data`, and publishes
only on host loopback:

| Endpoint | Port | Protocol |
| --- | --- | --- |
| REST / HTTP | `127.0.0.1:7071` | HTTP Cypher API, login, management |
| RPC | `127.0.0.1:9091` | native Python/C++ client (`enable_rpc`) |
| Bolt | `127.0.0.1:7687` | Neo4j-driver compatible path (`bolt_port`) |

Default credentials are `admin` / `73@TuGraph` (the inherited development
account). Change them before exposing the service to anything but localhost.

```bash
IMAGE="${QA_COMPILE_IMAGE:-graphfin-compile-arm64:local}"
docker rm -f graphfin-dev 2>/dev/null || true
docker volume create graphfin-dev-data >/dev/null
docker run -d --name graphfin-dev --restart unless-stopped \
  -p 127.0.0.1:7071:7071 -p 127.0.0.1:9091:9091 -p 127.0.0.1:7687:7687 \
  -v "$PWD:/workspace:ro" -v graphfin-dev-data:/data \
  -w /workspace/build/output \
  -e LD_LIBRARY_PATH=/workspace/build/output:/usr/local/lib64/lgraph:/usr/local/lib64:/usr/local/lib:/usr/lib/jvm/java-11-openjdk/lib/server \
  --ulimit nofile=1048576:1048576 \
  "$IMAGE" ./lgraph_server \
  -c lgraph_standalone.json --directory /data --host 0.0.0.0 \
  --port 7071 --rpc_port 9091 --bolt_port 7687 --enable_rpc true
```

Check readiness and logs:

```bash
docker ps --filter name=graphfin-dev
docker logs graphfin-dev 2>&1 | grep "Server started."
```

The data directory is the `/data` volume, so it survives container restarts.
`durable` is off by default for speed (a process crash keeps committed data; a
power loss may lose the last commits); add `--durable true` to `lgraph_server`
if you need each commit flushed immediately. To stop or start over:

```bash
docker stop graphfin-dev
docker start graphfin-dev
# destroy all data and start fresh:
docker rm -f graphfin-dev && docker volume rm graphfin-dev-data
```

## Verify from the host (REST)

Log in and run a trivial Cypher query:

```bash
TOKEN=$(curl -sS -X POST http://127.0.0.1:7071/login \
  -H 'Content-Type: application/json' \
  -d '{"user":"admin","password":"73@TuGraph"}' \
  | python3 -c 'import json, sys; print(json.load(sys.stdin)["jwt"])')
curl -sS -X POST http://127.0.0.1:7071/cypher \
  -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"script":"RETURN 1 AS ok","graph":"default"}'
```

Expected: `{"elapsed":...,"header":[{"name":"ok","type":0}],"result":[[1]],"size":1}`.

The same sequence in Python (standard library only):

```python
import json, urllib.request
base = "http://127.0.0.1:7071/"
def post(path, body, token=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    return json.loads(urllib.request.urlopen(req, timeout=30).read().decode())
token = post("login", {"user": "admin", "password": "73@TuGraph"})["jwt"]
print(post("cypher", {"script": "RETURN 1 AS ok", "graph": "default"}, token))
```

REST and Bolt return collection cells (maps, lists) as JSON text; parse them with
`json.loads` as described in the [series client contracts](architecture/09-series-client-contracts.md).

## Verify through RPC and Bolt

Native RPC from a Python process running on the same Linux/arm64 network (or
inside the compile image with `PYTHONPATH=/workspace/build/output` and
`LD_LIBRARY_PATH=/workspace/build/output:...`). On Docker Desktop, from another
container use `host.docker.internal:9091` instead of `127.0.0.1:9091`.

```python
import liblgraph_client_python
c = liblgraph_client_python.client("127.0.0.1:9091", "admin", "73@TuGraph")
print(c.callCypher("RETURN 1 AS ok", "default"))
c.logout()
```

Bolt with the pinned Neo4j Python driver (`python3 -m pip install neo4j==4.4.6`):

```python
from neo4j import GraphDatabase
driver = GraphDatabase.driver("bolt://127.0.0.1:7687",
                               auth=("admin", "73@TuGraph"))
with driver.session(database="default") as session:
    print(session.run("RETURN 1 AS ok").single()["ok"])
driver.close()
```

Both snippets return `1` against the server started above.

## Run the bundled examples

Each example declares its schema, writes observations and prints results/exports
against the `default` graph. They use only the Python standard library over REST:

```bash
python3 demo/SeriesTelemetry/telemetry.py --port 7071
python3 demo/SeriesFinancial/financial.py --port 7071
```

Expected output shape: `telemetry.py` prints `count=48 latest={...} mean_temp=21.1750 exported=48 rows to /tmp/telemetry_export.jsonl`;
`financial.py` prints `count=30 latest={...} mean_volume=1145 as_of={...} exported=30 rows to /tmp/financial_export.jsonl`.
The financial example compares `series.latest` with `series.as_of`, which is available in this branch
(`series.at` is the exact-timestamp alternative in older commits).

The demo schema creation is not idempotent: re-running on the same volume fails on
the already-existing label. Use a fresh volume or a fresh graph between runs.

The README's [30-second series example](../README.md#30-second-example) runs
against the same REST endpoint on port 7071.

## Local runtime image instead of building

An older local arm64 runtime image exists for the frozen pre-`series.as_of`
candidate: `graphfin/graphfin:0.1.0-alpha` (commit `5e31bacf`). It runs
`lgraph_server` in the foreground with HTTP 7071, RPC 9091 and Bolt 7687 and
stores data under `/data`, but it predates `series.as_of` and the HA setup fix.
Prefer the branch build above for downstream development. Upstream TuGraph
runtime images do not contain GraphFin's changes.

## Run merge gates without rebuilding

```bash
bash ci/merge/run.sh unit
bash ci/merge/run.sh smoke
bash ci/merge/run.sh clients
bash ci/merge/run.sh ha
```

Each gate starts an isolated container, mounts source read-only, and places fresh
results under `/tmp/graphfin-merge-results` on the host. Override `MERGE_RESULTS`
to archive elsewhere. Required skipped cases fail. The `clients` gate requires
the real pinned Neo4j driver and never downloads it implicitly. It may be installed
in the compile environment, or in a separate dependency directory using the same
Python environment; set `MERGE_PYTHON_DEPS` to mount that directory read-only.
The gate records its content hash, so dependency provisioning does not require
rebuilding the image. HA starts three servers and needs an appropriate resource budget.

Explicit one-time client dependency provisioning (the test run itself stays offline):

```bash
mkdir -p /tmp/graphfin-python-deps
docker run --rm --platform linux/arm64 \
  -v "$PWD:/workspace:ro" -v /tmp/graphfin-python-deps:/deps \
  graphfin-compile-arm64:local python3 -m pip install --target /deps \
  -r /workspace/ci/merge/requirements-clients.txt
MERGE_PYTHON_DEPS=/tmp/graphfin-python-deps bash ci/merge/run.sh clients
```

Do not run gates while source or binaries are changing: their provenance check
rejects such runs. The gates are subsets of the
[full post-merge qualification plan](testing/post-merge.md).
