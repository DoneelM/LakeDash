# Changelog

What changed in each release, newest first. A release is a git tag on `main` (`v1.0.0`, `v1.1.0`, ...): see
[docs/PROMOTION.md](docs/PROMOTION.md#tagging-a-release). The reasons behind each change are in
[docs/decisions/](docs/decisions/).

Version numbers: the first number changes when an upgrade needs you to change your dashboards or settings, the
second for new features, the third for fixes.

## Unreleased

Nothing yet.

## 1.0.0 (2026-12-16)

The first tagged release.

### Security
- The app's dependencies are locked to exact versions with hashes (`src/requirements.txt`, compiled from
  `src/requirements.in`). The lock includes the web server (FastAPI, Starlette, Uvicorn). Until now the app ran on
  the older versions Databricks Apps pre-installs, which have published Starlette vulnerabilities, while the tests
  ran on the newest ones. Decision 0027.
- A weekly dependency audit (`.github/workflows/audit.yml`), which also runs on any pull request that changes the
  dependency files.
- `SECURITY.md`: how to report a vulnerability privately and what to expect.

### Changed
- Installing for development is now two commands: `pip install -r src/requirements.txt`, then
  `pip install -r requirements-dev.txt` (test and lint tools, exact versions).
- Decision records are written "Accepted" in their pull request and dated the day the decision was made
  (`docs/decisions/README.md`).
- Troubleshooting: what to check when Databricks stops the app's compute or the warehouse refuses every statement
  (docs/OPERATIONS.md "When something goes wrong").

### Upgrade notes
- The first deploy after this change replaces the runtime's pre-installed FastAPI, Starlette and Uvicorn with the
  locked versions, so the dependency install step takes a little longer. Nothing in your dashboards changes.
- If you added a package to `src/requirements.txt` in your copy, move it to `src/requirements.in` and recompile
  the lockfile (docs/OPERATIONS.md "Dependencies").

## Before the first tagged release

LakeDash had no version tags before this file existed. The main changes, by the date they reached `main`:

| Date | Change | Decision |
|---|---|---|
| 2026-12-07 | Dashboard actions: status, owner and notes per row, saved in Lakebase | 0026 |
| 2026-12-03 | Renamed from LakeBoard to LakeDash | 0025 |
| 2026-12-02 | Usage records the filters people pick | 0024 |
| 2026-12-02 | Query review: every statement tagged, dataset performance from query history | 0023 |
| 2026-12-02 | Ask Genie as a side panel | 0022 |
| 2026-11-26 | Kit upgrade, City Trips flagship sample | 0021 |
| 2026-11-26 | Deploy updates an app that already exists | 0020 |
| 2026-11-26 | The app stops at start-up when the workspace host matches no environment | 0019 |
| 2026-11-23 | Publishing guards: reviewed pages, reviewed shared SQL, credential-free pull request checks | 0018 |
| 2026-11-23 | Navigation sub-menus | 0017 |
| 2026-11-18 | Selective refresh and query profiling | 0016 |
| 2026-11-18 | Review of deployed apps | 0015 |
| 2026-11-18 | Shared access, warm policy and honest freshness | 0013 |
| 2026-11-18 | Claude Dashboard artifacts run as they are | 0011 |
| 2026-11-17 | Workspace details in gitignored local files | 0010 |
| Earlier | One app with a folder per dashboard, queries as the viewer, caching and warming, promotion through dev, test and prod, Ask Genie, the freshness label | 0001 to 0009 |
