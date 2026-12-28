# GitHub Actions

[`ci`](.github/workflows/ci.yml) is the only workflow on `main` in
[idefinity/graphfin](https://github.com/idefinity/graphfin). A branch push to
`main` alone does not trigger a run.

| Trigger | Jobs | Estimated time |
| --- | --- | --- |
| `pull_request` targeting `main` | `lint`, `site` | 1–2 minutes |
| `push` of a `v*` tag or manual `workflow_dispatch` | `lint`, `site`, `ut_no_asan`, `ut_asan`, `it` | About 70 minutes |

- `lint` runs cpplint (`bash ./cpplint/check_all.sh`) and `python3 ci/release/check_docs.py`.
- `site` runs `npm ci`, `npx tsc --noEmit` and `npm test` in `site/` with Node.js 22.
- The three release jobs build C++ in Docker and run unit tests without ASan
  (`ut_no_asan`), unit tests with ASan (`ut_asan`) and integration tests (`it`).
  The workflow does not publish packages or create a GitHub release.

**Concurrency:** `cancel-in-progress: true` cancels a superseded run for the
same workflow and ref (`ci-${{ github.workflow }}-${{ github.ref }}`).

**Permissions:** `GITHUB_TOKEN` defaults to `contents: read`. The three Docker
jobs also request `actions: write` for the Buildx cache.
