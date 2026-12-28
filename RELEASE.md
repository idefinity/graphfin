# GraphFin release preparation

**GraphFin 0.1.0-alpha is an unreleased evaluation candidate** derived from
TuGraph 4.5.2. Its status is `alpha-release-preparation`. No release has been
approved, packaged or published. The planned tag `v0.1.0-alpha` does not exist.

## Version and compatibility policy

`VERSION` is the product distribution version. `PRODUCT.json` records
the product identity and upstream compatibility baseline. Do not lower the existing
`LGRAPH_VERSION_*` engine/database version to 0.1.0: those numbers also participate
in database compatibility checks. Keep the `lgraph_*` executable names, SDK
namespaces and on-disk markers until separately reviewed migrations exist.

CPack metadata identifies GraphFin. The runtime banner and CLI still identify
TuGraph 4.5.2. Release packages must report both product and engine identity.
Preserve Bolt compatibility when changing the display: the [server](src/server/bolt_handler.cpp)
reports `Neo4j/tugraph-db` and the [CLI](toolkits/lgraph_cli.cpp) checks for
`tugraph-db`.

Do not advertise downgrade, mixed-version HA, transparent sharding, online
migration, historical revision queries or fixed capacity without explicit support
and corresponding tests. Retain upstream LICENSE and source copyright notices.

## Candidate scope

The first candidate should cover local graph/series functionality and the validated
multi-graph lifecycle surface. HA is supported only if the merged HA gate and the
declared failure/recovery qualification pass. Sharding control-plane components
may be included as experimental internal components; live distributed routing
and migration remain outside the public support claim.

## Qualification record

The candidate is `main` at [`6a7fa8a5`](https://github.com/idefinity/graphfin/commit/6a7fa8a59f177875e62e9ad8e2c48228bcb77b44).
[PR #8](https://github.com/idefinity/graphfin/pull/8) (`feature/series-append`)
and [PR #9](https://github.com/idefinity/graphfin/pull/9) (`feature/build-perf`)
both merged into `main` on 2026-11-27 UTC.

The administrator handbook (`docs/handbook/ch7-status.tex`) records a clean
arm64 build in 2,659 s on CentOS 7.9 with GCC 8.4.0, `RelWithDebInfo`,
`BUILD_PROCEDURE=OFF` and `JOBS=2`. It reports `source.commit=6a7fa8a5…` and
`source.dirty={}` in each gate manifest. The run used
`graphfin-compile-arm64:tools` with `QA_SKIP_IMAGE_PIN=1`; the image ID remains
unverified against the [pinned baseline](qa/local/images.lock).

| Merge gate | Passed | Scope |
| --- | --- | --- |
| `unit` | 121/121 | The `merge-unit` filter selects a subset of `unit_test` |
| `smoke` | 4/4 | Finance and telemetry fixtures across eviction, restart, recreation and snapshot restore |
| `clients` | 16/16 | Client contracts and recovery with `neo4j==4.4.6` |
| `ha` | 2/2 | Reconciliation of acknowledged vertex and edge series on every replica after leader loss and restart |

All four gates recorded **zero failures and zero skips**. Two targeted GoogleTest
runs also passed (**2/2 + 5/5**). The local evidence bundle (manifests, hashes,
XML and logs) was stored under `/tmp` and is **not archived in the repository**.
These results predate `series.as_of` in the current development sources.

The handbook also records ten additional integration suites at `6a7fa8a5`.
Nine passed. They include graph-only recovery after a mid-write `SIGKILL` and
restore of a quiescent multi-graph snapshot; they do not satisfy the full
MERGE-07 (mixed graph/series transaction in flight around commit
acknowledgement) and MERGE-08 (ingest during snapshot; interrupted snapshot or
backup) criteria in [the test matrix](docs/testing/post-merge.md). The tenth
suite, HA chaos, required a test setup fix.

### Development branch: `series.as_of` and HA setup fix

The development branch at commit `eb207fe2c2b3cb7bbcf3ce5124a613ce46a90cc1`
adds `series.as_of`, the race-free HA sentinel setup, the HA deadline
hardening and this documentation reconciliation. Clean-tree gates ran on both
arm64 (`graphfin-compile-arm64:tools`, `QA_SKIP_IMAGE_PIN=1`) and x86_64
(`tugraph/tugraph-compile-centos7:latest`, clean from-source build on
`pdfexe@192.168.31.98`) and are archived in
[release/evidence/0.1.0-alpha](release/evidence/0.1.0-alpha/README.md):

| Suite | Passed (arm64 and x86_64) | Scope |
| --- | --- | --- |
| `unit` | 126/126 | `merge-unit` filter including the new `AsOf` tests |
| `smoke` | 4/4 | Finance and telemetry fixtures |
| `clients` | 17/17 | Includes `test_as_of_vertex_and_edge_wire`, `neo4j==4.4.6` |
| `ha` | 2/2 | Three-node series reconciliation after leader loss |
| `ha-chaos` | 11/11 | `test_ha_chaos.py` with the race-free sentinel setup |
| deadline unit test | 10/10 | `test/integration/test_ha_util_deadline.py` |

All gates and extra suites recorded zero failures and zero skips, and every
manifest records `source.commit=eb207fe2…` with `source.dirty={}`.
`TestQuery.TestCypherSuite` and `TestQuery.TestGqlSuite` also passed on the
same binaries. These results are evidence for the development changes, not
release approval; the remaining requirements below are unchanged.

### Remaining release requirements

| Area | Status and required work |
| --- | --- |
| Crash atomicity and snapshot recovery (MERGE-07/08) | Local evidence covers graph-only recovery and quiescent multi-graph restore. Mixed graph/series commit-boundary crash injection, ingest during snapshot, and interrupted snapshot/backup qualification remain open. |
| HA chaos (MERGE-09/10) | The sentinel setup fix is included in this branch and `test_ha_chaos.py` passed 11/11 at `eb207fe2` on arm64 and x86_64 (archived evidence). Rerun on the final release candidate; network partitions, in-flight writes and extended soak remain open. |
| Access control (MERGE-13) | Graph-level ACL checks passed 8/8. Complete the series-specific permission denial matrix. |
| Sanitizers (MERGE-16) | Full ASan, UBSan and TSan runs are outstanding. |
| Performance and soak | Set numeric performance budgets. Only a two-minute soak was recorded; the 24-hour and 72-hour runs have yet to start. |
| Product identity | Update the runtime banner and CLI to show GraphFin alongside the TuGraph 4.5.2 compatibility version. |
| Packaging (MERGE-17) | Build release packages, generate checksums, and run clean-install and backup/restore smoke tests on the packages. |
| Approval and publication | Archive and review evidence for the final commit before creating `v0.1.0-alpha` and publishing the GitHub prerelease. |

## Build, validate, package, publish

1. Freeze the candidate source and build configuration. Run one incremental build
   during development; perform the final clean build in an isolated build tree.
   Do not erase the shared development tree or rebuild for each pytest run.
2. Run `bash ci/merge/run.sh unit`, `smoke`, `clients`, and `ha` as applicable.
   Provision the real driver in the selected image first. Archive each run's XML,
   manifest and logs; required skips reject the candidate. The GitHub `ci`
   workflow compiles only for `v*` tags or an explicit manual dispatch; pull
   requests run lint/site checks only, so manual gates remain authoritative.
3. Close the release-scope rows in [the test matrix](docs/testing/post-merge.md).
   Agree numeric scale/latency/memory budgets and archive dedicated benchmark and
   soak records. Parent-branch results are not merged-release evidence.
4. Confirm `PRODUCT.json`/`VERSION`, update the bilingual READMEs and release notes,
   and finish product display/package metadata without changing storage identity.
   Run `python3 ci/release/check_docs.py`.
5. Build source and runtime packages from the selected commit, with upstream
   notices and runtime dependencies. Name artifacts with product version, OS and
   architecture. Produce SHA-256 checksums and a build manifest. Validate a clean
   installation, example queries, restart, and an actual backup/restore.
6. Create an annotated candidate tag only after the evidence is reviewed. A tag
   identifies the exact commit; assets must derive from that commit. Publish to
   the confirmed repository/registry, mark an RC as a prerelease, and include
   checksums, compatibility limits and evidence links. Never overwrite a release
   asset or tag to silently change its contents.

The inherited `ci/build_release.sh` and CPack recipes still need qualification.
Keep download and image URLs out of the READMEs until publication. The local
merge gates and GitHub CI perform validation only.

**No release packages, `v0.1.0-alpha` tag or GitHub release exist for this candidate.**
