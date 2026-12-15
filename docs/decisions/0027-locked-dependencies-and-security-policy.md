# 0027. Locked dependencies, a weekly audit, a security policy and tagged releases

- **Status:** Accepted
- **Date:** 2026-12-14 (proposal on `feature/locked-dependencies`)
- **Links:** Databricks partner guide, [Building Databricks Apps for Marketplace](https://databrickslabs.github.io/partner-architecture/databricks-apps/marketplace-apps),
  used here as a public checklist for an app that other organisations install

## Context
Three gaps, found by reading the project against Databricks' published guidance for apps that are installed into
someone else's workspace.

**Dependencies were not locked, and the web server was not listed at all.** `src/requirements.txt` held five
packages as ranges (`databricks-sdk>=0.115`). FastAPI and Uvicorn were not in it: the deployed app used whatever
Databricks Apps pre-installs. The Databricks documentation lists those as `fastapi 0.115.0` and
`uvicorn[standard] 0.30.6`. CI installed the newest FastAPI by name, so the tests ran on different versions from
the deployed app. FastAPI 0.115.0 only accepts Starlette below 0.39, and `pip-audit` reports seven published
advisories for Starlette 0.38.6, the newest version that fits.

**No way to report a vulnerability.** `CONTRIBUTING.md` sent people to GitHub's "Report a vulnerability", but
private vulnerability reporting was not switched on for the repository, and there was no `SECURITY.md`.

**No releases.** The repository had no tags and no changelog, so a copy could only follow `main`, and "which version
are you on" had no answer.

## Decision
1. **Lock every dependency.** `src/requirements.in` holds what the app needs, as ranges, and is the file people edit.
   `src/requirements.txt` is compiled from it with `uv pip compile --universal --python-version 3.11
   --generate-hashes`: 37 packages at exact versions with hashes, one file for Linux, macOS and Windows. It is still
   the file Databricks Apps installs (`pip install -r requirements.txt`).
2. **List the web server.** `fastapi` and `uvicorn[standard]` are in `src/requirements.in`, so the lockfile's
   versions replace the pre-installed ones. The app, the tests and the audit now use the same versions.
3. **Dev tools in their own file.** `requirements-dev.txt` holds pytest, httpx and ruff at exact versions. It is
   installed in a second `pip` command, because pip checks hashes for everything named alongside the lockfile.
4. **Audit weekly.** `.github/workflows/audit.yml` runs `pip-audit` on the lockfile every Sunday, on demand, and on
   pull requests that change the dependency files. It uses no secrets.
5. **`SECURITY.md`**: report through GitHub private vulnerability reporting; targets of 5 business days to
   acknowledge, 10 to assess, 30 for a fix or workaround to a high-severity problem.
6. **`CHANGELOG.md` and tags.** A release is an annotated tag on `main`, made by a person after the prod deploy is
   reviewed (`docs/PROMOTION.md`). The first is `v1.0.0`.
7. **A comment in `src/portal/auth.py`** saying that the forwarded token is the viewer's on-behalf-of token and why
   the SDK call names `auth_type="pat"`. No behaviour change.

Checked and deliberately left as they are:
- **Host resolution stays fail-closed (decision 0019).** A copy with one workspace and one app sets `PORTAL_ENV`
  in its `src/app.yaml`. Falling back to prod on an unknown host was considered and rejected again: it is exactly
  what 0019 removed.
- **Optional features already degrade without errors** when they are not set up: Ask Genie
  (`test_genie_page_config_only_where_a_space_exists`, `test_genie_side_failures_become_plain_messages`), dashboard
  actions (decision 0026), the usage table (a failed write is logged and dropped) and map tiles (the points still plot).
- **Health:** `/api/health` is documented in `docs/OPERATIONS.md`.
- **Cold start:** 1.6 seconds from process start to the first `/api/health` answer, median of five runs on a
  4-core Linux machine with the locked versions. The guide's target is under 10 seconds.

## Why
- A range is a release that changes on the day a package publishes a new version, with nobody having tested it.
- Tests that run on other versions than the deployed app prove less than they appear to.
- Hashes mean the install fails, instead of quietly succeeding, if a package file is not the one that was locked.
- A reporting path that does not work is worse than none: the reporter's next step is a public issue.

## Limitations
- **The pre-installed versions come from the documentation**, not from a running app. The first deploy to dev is
  the real test that the lockfile replaces them cleanly. It was not possible to deploy from the session that wrote
  this.
- **The runtime's other pre-installed packages stay installed** (Streamlit, Gradio, Dash and others). LakeDash never
  imports them, but they are not in the lockfile, and pip may print dependency-conflict warnings about them during
  the install. Opting out of pre-installed libraries is offered only for horizontally scaled apps.
- **Hashes assume the public package index.** A private mirror that rebuilds wheels would fail the hash check.
- **The lockfile needs upkeep.** When the audit fails, someone has to recompile and open a pull request.
- **Dev tools are exact versions without hashes.**
- **A deprecation warning in the tests:** Starlette's test client now prefers `httpx2` over `httpx`. Not changed here.
- **Settings only a repository owner can change** are not part of this pull request: switch on private vulnerability
  reporting (Settings, Advanced Security), and protect `main`, `release` and `develop` (they were unprotected when
  this was written).
- **One reviewer.** The guide asks for two-person approval; `CODEOWNERS` already records that the project has one
  reviewing identity. No file fixes that.
- **No OpenTelemetry instrumentation yet.** The guide wraps the start command in `opentelemetry-instrument`.
  Databricks sets the collector endpoint only when an admin has enabled app telemetry. Tested locally with telemetry
  off: the wrapper then tries `localhost:4317` and writes a warning and an error to the log for every failed export.
  Adding it for every install would fill the logs of every app that has not enabled telemetry, so it waits until it
  can be tried in a workspace with app telemetry enabled.
- **`health_check:` is not set in `app.yaml`.** A failed check stops a standard app, and it could not be tried in a
  workspace from here.

## Alternatives considered
- **Exact versions without hashes.** Simpler, but a replaced file on the index would install without complaint.
- **Lock only the five packages already listed.** Leaves the web server on the runtime's versions, which is the
  actual problem.
- **Pin FastAPI and Uvicorn to the runtime's versions.** No change at deploy time, but it locks in Starlette 0.38.
- **`pyproject.toml` with `uv.lock`.** Databricks Apps supports it, but only when there is no `requirements.txt`,
  and every install command in the docs and both pipelines would change. Possible later.
- **Dependabot.** A stream of pull requests for a project with one maintainer. The weekly audit is the signal that
  matters; routine updates are one command.
- **Run as prod when the host matches nothing.** Rejected, as in decision 0019.

## Changing it later
- Add or update a package: `src/requirements.in`, then the compile command in `docs/OPERATIONS.md` "Dependencies".
- The audit's schedule and the `pip-audit` version: `.github/workflows/audit.yml`.
- The tests are in `tests/test_dependencies.py`: every pin is exact and hashed, everything in `requirements.in` is
  locked, the web server is locked, and no command installs anything alongside the lockfile.
- The response targets are in `SECURITY.md`. Change them there if the team's capacity changes.

## Links
`src/requirements.in`, `src/requirements.txt`, `requirements-dev.txt`, `.github/workflows/audit.yml`, `SECURITY.md`,
`CHANGELOG.md`, `docs/OPERATIONS.md` "Dependencies", `docs/PROMOTION.md` "Tagging a release",
`tests/test_dependencies.py`. Databricks docs:
[Manage dependencies for a Databricks app](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/dependencies),
[App telemetry](https://docs.databricks.com/aws/en/dev-tools/databricks-apps/observability).
