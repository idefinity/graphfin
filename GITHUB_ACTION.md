# GitHub Actions

[`ci`](.github/workflows/ci.yml) is the only workflow on `main` in
[idefinity/graphfin](https://github.com/idefinity/graphfin). A branch push to
`main` alone does not trigger a run.

| Trigger | Jobs | Estimated time |
| --- | --- | --- |
| `pull_request` targeting `main` | `lint`, `site`, `ut_no_asan`, `ut_asan`, `it` | 2 minutes for `lint`/`site`; about 45–70 minutes for the three C++ Docker jobs |
| `push` of a `v*` tag or manual `workflow_dispatch` | `lint`, `site`, `ut_no_asan`, `ut_asan`, `it` | About 70 minutes |

- `lint` runs cpplint (`bash ./cpplint/check_all.sh`) and `python3 ci/release/check_docs.py`.
- `site` runs `npm ci`, `npx tsc --noEmit` and `npm test` in `site/` with Node.js 22.
- The three C++ jobs build the project in Docker with
  `ci/images/github-ci-ubuntu-latest-Dockerfile` (`tugraph/tugraph-compile-centos7:latest`):
  - `ut_no_asan` builds `Coverage`;
  - `ut_asan` builds `Debug` with `ENABLE_ASAN=ON`;
  - `it` builds `Coverage`.
  On `pull_request` the build script runs with `CI_MODE=pr` and executes the
  official merge gates via `ci/merge/run.py`: `unit` for the two `ut` jobs, and
  `smoke`, `ha` and `clients` (with the pinned `neo4j==4.4.6` target installed
  from `ci/merge/requirements-clients.txt`) for `it`. For `v*` tags and manual
  dispatches it runs with `CI_MODE=full` and executes the legacy full TuGraph
  unit/integration suites. The workflow does not publish packages or create a
  GitHub release.

**Concurrency:** `cancel-in-progress: true` cancels a superseded run for the
same workflow and ref (`ci-${{ github.workflow }}-${{ github.ref }}`).

**Permissions:** `GITHUB_TOKEN` defaults to `contents: read`. The three Docker
jobs also request `actions: write` for the Buildx cache.
