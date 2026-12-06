# 0025. Rename LakeBoard to LakeDash

- **Status:** Accepted
- **Date:** 2026-12-03
- **Links:** pull request "Rename LakeBoard to LakeDash"

## Context
The project is renamed LakeDash: the GitHub repository (`DoneelM/LakeBoard` → `DoneelM/LakeDash`), the product name,
and the names it creates in Databricks. Only a dev deployment is in real use, so renaming the technical names now
is cheap; once others deploy it, it isn't.

## Decision
- **Everything current says LakeDash:** the bundle (`lakedash`), the apps (`lakedash-dev`, `lakedash-test`,
  `lakedash`), the default groups (`lakedash-users`, `lakedash-admins`), the Azure DevOps example's variable groups,
  the query tags (`lakedash_kind`, `lakedash_env`, `lakedash_dataset`), the statement comment (`/* lakedash:… */`),
  the access-check alias, the browser global (`window.LakeDashSourceGroups`), the brand and the docs.
- **The old name is still read, never written,** in two places:
  - `page: lakeboard` in a `dashboard.yml` means `page: lakedash` (`PAGE_ALIASES` in `src/portal/registry.py`), so
    dashboard folders written before the rename keep loading.
  - `scripts/query_review.py` matches both the old and new comment, tags and access alias, so query history from
    before the rename still counts (decision 0023).
- **The official repository is known by its id** (`github.repository_id`, 1461077576) in
  `.github/workflows/deploy.yml`, not its name, so this rename and a later move to an organisation change nothing
  there.
- **History stays as written:** decision records and `docs/board.md` keep "LakeBoard" where they describe the past
  (AGENTS.md rule 9).

## Why
- One name everywhere, before anyone else depends on the old one.
- Reading the old names costs two small mappings and keeps existing dashboards and history working.
- The repository id survives renames and transfers; a name doesn't.

## Limitations
- Databricks apps can't be renamed. The first deploy after this change creates new apps with new URLs; the old apps
  (`lakeboard-dev`, `lakeboard-test`, `lakeboard`) and their bundle folders are deleted by hand afterwards.
- The new groups must exist before that first deploy: the bundle grants the app to `lakedash-users`.
- `query_review.py` finds the app's own runs by the app's service principal. The new apps have new principals, so
  older runs without tags or comments, made by the old apps, are no longer found that way. Tagged and commented runs
  still are.
- GitHub doesn't redirect Pages addresses after a rename; the website moves to its own domain (lakedash.dev).

## Alternatives considered
- Rename only the display name: no redeploy, but two names in the code and the workspace forever.
- A new repository instead of a rename: loses issues, pull requests, stars and redirects for nothing.

## Changing it later
Drop `PAGE_ALIASES` and the `lakeboard` patterns in `scripts/query_review.py` once no dashboard folder says
`page: lakeboard` and no history older than the rename is needed.

## Links
`src/portal/registry.py`; `scripts/query_review.py`; `.github/workflows/deploy.yml`; decisions 0011, 0018, 0023.
