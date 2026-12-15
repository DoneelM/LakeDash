# 0026. Dashboard actions: status, owner and notes per row, in Lakebase

- **Status:** Accepted
- **Date:** 2026-12-07 (merged to main in #70)
- **Links:** feature branch `feature/dashboard-actions`

## Context
LakeDash was read-only by design: `docs/DESIGN.md` listed "write-back or data entry" as a non-goal, and every
dataset is a single `SELECT`. Teams moving operational reports to LakeDash want to act on what they see: take a
ticket, mark a machine inspected, record why. Today that happens in a spreadsheet or another app beside the
dashboard. `DoneelM/machine-worklist` showed the pattern on Databricks: a ranked list read from Delta tables, with
claim, note and outcome buttons whose state lives in Lakebase (Postgres). Lakebase is enabled in the workspace this
project is developed against.

## Decision
- **Unity Catalog stays read-only.** Dataset SQL keeps every rule it had. The non-goal becomes "writing to Unity
  Catalog, or free-form data entry".
- **Writes go to Lakebase, only through declared actions.** An `actions:` block in `dashboard.yml` names one dataset,
  its key column, a list of statuses (the first is where every row starts), who may act (`groups`, required) and 1 to
  8 buttons. A button may set the status, take or clear ownership and take a note. Nothing else can write: no SQL,
  no free-form fields, no new tables. The block is reviewed with the rest of the dashboard.
- **Unity Catalog decides which rows each person can act on.** Every read of saved state, every press and every
  history request is checked against the viewer's own result for that dataset (the same cached, access-checked read
  a page makes). A row that isn't in your data can't be seen or changed, whatever the browser sends.
- **The app writes as its service principal and records the person from their sign-in** (`current_user`), never
  from the request body.
- **Storage:** schema `lakedash`, created by the app on first use. `item_state` holds the current status, owner,
  latest note and a version per environment, dashboard and row; `action_log` appends every press. A press sends the
  version the page saw; a different current version is refused with 409 and the latest state, so two people can't
  overwrite each other. Both rows change in one transaction.
- **Requests:** `GET /api/d/<slug>/actions`, `POST /api/d/<slug>/actions/<button>`, `GET .../actions/history`. Writes
  must be JSON and same-origin. Notes are at most 2,000 characters, keys at most 200.
- **Browser:** `dash.actions` (state, `item`, `run`, `history`) and `kit.actions` / `kit.statusTag`. A refresh reloads
  the saved state only after its dataset has been re-run, since the server reads that cached result.
- **Optional per environment.** Without a Lakebase connection (`LAKEBASE_ENDPOINT` plus the resource's `PG*`
  variables, or `LAKEDASH_PG_DSN` locally) the dashboards load with their buttons disabled.
- **One Lakebase branch per environment, wired by the deploy.** A GitHub environment variable `LAKEBASE_BRANCH` makes
  the deploy add the app's `postgres` resource and `LAKEBASE_ENDPOINT`, in the same generated files that already
  carry the workspace host (decision 0010), so nothing workspace-specific is committed and forks deploy unchanged.
  Environments get separate branches, not one shared database, because each app's service principal would otherwise
  find the `lakedash` schema owned by another app.
- **Sample:** `support-worklist`, on `samples.wanderbricks.customer_support_logs`.

## Why
- Acting on a row is what turns a report into a worklist, and it is what Power BI does poorly.
- Keeping Unity Catalog read-only keeps the governance claim simple and true: dashboards can't change governed data.
- Checking every action against the viewer's own result means a row filter or a dataset group in Unity Catalog also
  governs the actions, with no second permission model to keep in step.
- Lakebase gives row-level transactions and low latency, which a SQL warehouse writing to Delta doesn't.
- A fixed shape (status, owner, note) can be checked automatically and reviewed in one look; free-form writes can't.

## Limitations
- **Postgres permissions don't govern actions; the app does.** The service principal can write any row in `lakedash`.
  Anyone with Lakebase access beyond the app (workspace admins, the project owner) can read or change the tables.
- **Notes are visible to everyone who can see the row,** including in history. They are not masked or filtered by
  Unity Catalog policies. Don't ask people to write sensitive data in them.
- **Keys must be stable.** State follows the key value. If the dataset's key changes meaning, old state attaches to
  the wrong row. A row that leaves the dataset keeps its state, unseen, until it returns.
- **A truncated result** (over `PORTAL_MAX_ROWS`) only allows actions on the rows that came back.
- **One connection per request,** no pool. Fine for a team's worklist; a high-traffic page would need a pool.
- **No undo or delete.** Reopen is the way back; the log keeps everything.
- **Verified on dev only.** The first deploy with `LAKEBASE_BRANCH` set (6 December 2026) attached the resource,
  Databricks created the app's Postgres role, and a press from the page saved. Test and prod are untested until they
  are promoted with their own branch variables. (Promoted since: see the update of 2026-12-15 below.)
- **The deployer needs Can manage on the Lakebase project** to attach it to the app, which is more than deploying
  needs elsewhere. Grant it on the one project only.

## Update 2026-12-15: promoted to test and prod
The feature reached test on 6 December 2026 and prod on 7 December 2026, each with its own `LAKEBASE_BRANCH`
variable set, and both deploys finished with the app started. The first prod deploy failed because the variable
named a branch that does not exist; with the name corrected, the re-run succeeded. Still not recorded here: a
press from the page that saved on test or on prod. Dev is the only environment where that was watched.

## Alternatives considered
- **Write to Delta tables in Unity Catalog.** Keeps one governance model, but every press would be a warehouse
  statement (seconds, not milliseconds), concurrent updates to one table conflict, and LakeDash would need write
  grants on governed data, which is exactly what the read-only claim rules out.
- **Act as the viewer in Lakebase** (the `postgres` user scope). Each person would need a Postgres role, and the
  scope is in preview on Azure. Revisit when it is generally available; the API would not change.
- **Free-form forms or SQL `INSERT` files per dashboard.** Far more flexible, far harder to review and check.
- **A separate app per worklist** (as machine-worklist). Works, but costs an app each and loses the shared portal.

## Changing it later
The manifest rules are in `src/portal/registry.py` (`parse_actions`), storage in `src/portal/actions.py`, routes in
`src/app.py`, the browser side in `src/static/dash.js` and `kit.js`. New button effects (for example an assignee
picker or a due date) would add fields to `Button` and columns to `item_state`, with a migration in the same DDL
block. Moving to per-viewer Postgres roles would change only `store_from_env`.

## Links
- docs/AUTHORING.md, "Actions (optional)"; docs/OPERATIONS.md, "Dashboard actions (Lakebase)"
- `src/dashboards/support-worklist/`; tests in `tests/test_actions.py`
