# 0023. Query review: tag every statement and report dataset performance from query history

- **Status:** In progress
- **Date:** 2026-12-02 (proposal on `feature/query-review`)
- **Links:** pull request "Query tags and query review"

## Context
Dashboards run their dataset SQL on the SQL warehouse as the signed-in viewer (decision 0002), or as the app's
service principal for warming and `auth: app` datasets (decision 0003). Query History therefore lists people, not
the app, and nothing in a record said which dashboard or dataset it came from. The app log has a `dataset_query`
line with the statement ID (decision 0016), but app logs only reach back to the last restart.

Databricks shows "performance insights" (for example "add a filter on the clustering key") in Query History and
Query Profile, with an "Optimize with Genie Code" button. There is no documented API or system table for the
insights themselves. The metrics behind them are in `system.query.history` and the Query History API.

## Decision
- **Tag.** `run_sql` (`src/portal/data.py`) puts `/* lakeboard:<slug>/<dataset> <env> */` on its own first line of
  every statement it runs (`query_tag()`, `tagged()`). Other statements get their own labels:
  `access:<slug>/<dataset>` for the shared-data access check (`src/portal/access.py`), `usage` for page-view inserts
  (`src/portal/usage.py`), `check:<slug>/<dataset>` for `scripts/check.py`, `compare:<slug>/<dataset>` for
  `scripts/compare_snapshot.py`, and `grants` for `scripts/grant_app_access.py --apply`. The environment comes
  from `current_env()` (`unknown` if it can't be resolved; the scripts pass their `--env`). The label keeps only
  letters, digits and `_ . / : -`, so it can't close the comment.
  - What doesn't change: `Dataset.sql`, parameter binding (the markers are untouched), cache keys (built from slug,
    dataset, owner and bound values, not SQL text), the access-check cache key, the `LIMIT 0` wrappers (the tag goes
    before them) and the `dataset_query` log line. Databricks' result cache ignores comments, so the tag should not
    stop result-cache hits; confirm it on your own warehouse with two identical runs.
- **Report.** `scripts/query_review.py --env prod --profile <p> --warehouse <id> --days 14 [--out <file.md>]`:
  - Read-only: two `SELECT`s on `system.query.history` (the distinct statement texts, then the metrics) and one read
    of the app to find its service principal. Nothing is company- or workspace-specific in the script: the
    warehouse is an argument (default `DATABRICKS_WAREHOUSE_ID`), the app name defaults to `databricks.yml`'s
    (`--app` overrides it) and `--app-sp` gives the service principal directly.
  - Candidates are records on that warehouse that carry the tag, were run by the app's service principal, or are
    Statement Execution API `SELECT`s from an unnamed client (the SDK's calls show as `unknown`). `--all-clients`
    drops the last condition.
  - Attribution, in order: the tag; the dataset's SQL text with whitespace ignored; or, for an older version of a
    dataset's SQL, the most similar dataset text (at least 60 shared leading characters or the same first `--`
    comment line, similarity at least 0.6, and clearly better than the runner-up). Script runs and access checks
    (tagged, or recognised by their `... AS lakeboard_access LIMIT 0` wrapper) are counted apart; access checks are
    also shown per dataset. `--app-log` cross-checks `dataset_query` statement IDs from a saved app log.
  - Per dataset: runs (viewer and app), distinct viewers (a count only: `executed_by` is hashed with a random salt
    inside the query, so the hashes mean nothing outside one run), failures, result-cache hits, access checks,
    p50/p95 time for viewer and app runs, p95 queue, start-up and compile time, total time, median bytes, files read
    and pruned, pruning %, rows read (median and max), rows out, spill, total bytes. Failed runs and result-cache hits
    are left out of timing and scan figures.
  - Flags that approximate the insights, each with up to three example statement IDs (worst first): `poor-pruning`
    (median read at least 1 GiB with under 50% of files pruned), `spill` (any run spilling at least 1 MiB),
    `queueing` (p95 waiting at capacity at least 10 s), `compile` (p95 at least 5 s), `scan-few-rows` (median at
    least 10 million rows read with at most 0.1% out), `slow-p95` (p95 at least 30 s). The thresholds are the
    `Thresholds` defaults in the script.
  - Markdown output. Write it under `usage/` (gitignored): it names the warehouse and statement IDs, and a fork's
    reports don't belong in its repository.
- **Tests:** `tests/test_query_review.py` covers the tag (format, sanitising, `run_sql` sending it with parameters
  unchanged, every sample dataset attributed both tagged and untagged), attribution (exact, older versions, sibling
  datasets that share comment lines, script runs, access checks, usage inserts, other tools) and every flag rule.
  The access-check and usage tests assert their labels. No network.

## Why
- The tag makes attribution exact and cheap from the day it is deployed, including for runs the app log no longer
  holds and for local runs. A comment needs no API or SDK change and survives into Query History as written.
- Text matching covers history from before the tag.
- Viewer counts are enough to judge reach; names add nothing to a performance review and would put people's data
  in a report (AGENTS.md rule 4).
- The rules point a person at the right Query Profile, which is where the real insights are.

## Limitations
(Updated 2026-12-02 for the change below.)
- **Statement text is masked by default.** Since 26 Aug 2026 `statement_text` shows `<REDACTED>` to anyone who is
  not an account admin or a member of the `databricks_pii_access` account group, so the comment tag and text matching
  only work for those people. Query tags are not masked: once a LakeBoard version that sends them is deployed, its
  runs are attributed for any reader with `SELECT` on `system.query.history`. Runs from before that deploy carry no
  query tags and still need unmasked text. The report warns when most records are masked and few are tagged, and
  exits 2 when nothing could be attributed.
- **Text matches carry no environment.** Tagged runs count only for the environment in their tag; untagged runs
  matched by SQL text count for whichever `--env` the report is for, so on a shared warehouse they can include
  another environment's runs of the same SQL.
- **The insights themselves are UI-only.** The report approximates them from metrics; open the example statement
  IDs in Query History, then Query Profile, to see what Databricks actually suggests.
- **System table access is needed:** `SELECT` on `system.query.history` and `CAN USE` on the warehouse. Without it,
  `databricks query-history list --include-metrics` covers the same warehouse, but the script does not use it.
- **Delay:** records reach `system.query.history` about an hour after the query. The last hour is missing.
- **Shared warehouses:** when other tools use the same warehouse, untagged records are only found if they come from
  an unnamed Statement Execution API client; a LakeBoard run relabelled by another client is missed unless
  `--all-clients` is used.
- **Local runs look like the app.** `scripts/run_local.*` against a workspace runs the same SQL with the same tag;
  only the identity differs.
- **Row filters and column masks hide scans.** For people and service principals a row filter or mask applies to,
  the warehouse can report only the small joined tables, not the filtered table's scan. "Rows read (max)" shows the
  full scan when someone the policy exempts has run the same SQL.
- **Older SQL versions** are matched by similarity; very different old versions, or two datasets whose texts are
  nearly the same, stay unattributed (counted as ambiguous).
- Medians describe the current state; a dataset whose source changed during the window shows it in the totals but
  not in the medians.

## Alternatives considered
- **Statement Execution API query tags** (`query_tags` on `execute_statement`, the `query_tags` column of
  `system.query.history`). Cleaner than a comment, but needs a newer `databricks-sdk` than some installs have.
  Worth adding next to the comment later; the script would then read `query_tags` first. (Adopted next to the
  comment later the same day; see the change below.)
- **Statement IDs from the app log only.** Exact, but the log only reaches back to the last restart.
- **The Query History API instead of the system table.** No hour's delay, but paged and harder to aggregate over
  weeks. Kept as the fallback when the system table can't be read.
- **Scraping the insights from the UI.** No supported API; not done.

## Validating and applying a recommendation
- **SQL rewrites** (a dashboard's `sql/*.sql`, its own pull request): run the old and new SQL with the same
  parameters and compare the results row for row (for example a hash of the sorted rows, or `EXCEPT` both ways).
  Compare time, bytes, files read and pruned before and after with a few runs each, interleaved, and with the result
  cache defeated (it ignores comments, so change a real literal or parameter). Record the numbers in the pull request.
- **Table changes** (`OPTIMIZE`, statistics, clustering keys, pre-aggregated tables) are DDL on tables LakeBoard
  only reads (AGENTS.md rule 2). Take the report's numbers and statement IDs to whoever owns the tables.
- **Warehouse or warming changes** (max clusters, fewer `warm:` entries, different warm times): `dashboard.yml`,
  `src/environments.yml` and the warehouse settings.
- After any change, run the review again for the same window length and compare.

## Changing it later
Thresholds are the `Thresholds` defaults in `scripts/query_review.py`; the tag is `query_tag()` in
`src/portal/data.py`. A new kind of statement should pass `tag=` to `run_sql` (or use `tagged()`) so it is labelled.

## Links
- Decisions 0002 (queries run as the viewer), 0003 (caching and warming), 0013 (shared access checks), 0016
  (statement IDs in the app log).
- [OPERATIONS.md](../OPERATIONS.md) "Profile a slow dataset"; [AUTHORING.md](../AUTHORING.md) "SQL rules".
- [Query history](https://docs.databricks.com/aws/en/sql/user/queries/query-history) ·
  [Query performance insights](https://docs.databricks.com/aws/en/sql/user/queries/performance-insights) ·
  [Query history system table](https://docs.databricks.com/aws/en/admin/system-tables/query-history)

## Change, 2026-12-02: query tags, the tag's environment, and datasets with no runs
An automated review of the pull request found three problems, all fixed here.
- **Masked statement text (P1).** Since 26 Aug 2026 `system.query.history.statement_text` (and the Query History
  API's query text) is `<REDACTED>` unless the reader is an account admin or in the `databricks_pii_access` account
  group ([statement text masking](https://learn.microsoft.com/azure/databricks/admin/system-tables/query-history#statement-text-masking)).
  The report attributed runs only by text, so for anyone else it was silently empty. Fix:
  - Every statement also carries Statement Execution API **query tags**: `lakeboard_kind` (`dataset`, `access`,
    `check`, `compare`, `usage`, `grants`), `lakeboard_env`, and `lakeboard_dataset` (`<slug>/<dataset>`) for dataset
    runs, shared-data access checks, `check.py` and `compare_snapshot.py`. `query_tags()` in `src/portal/data.py`
    builds them from the same label as the comment; `run_sql` (datasets and access checks), the usage insert,
    `check.py`, `compare_snapshot.py` and `grant_app_access.py --apply` send them. Values keep only letters, digits
    and `_ . / -`, at most 128 characters; keys avoid the characters query tags forbid. The comment stays, for
    people reading Query History. In `system.query.history` the tags are the `query_tags` column, a
    `map<string,string>`, for example `query_tags['lakeboard_dataset']`.
  - `query_tags` arrived in `databricks-sdk` 0.86.0 (0.85.0's `execute_statement` has no `query_tags`, 0.86.0's has
    it, matching the "Minimum version 0.86.0" in the query tags documentation). The existing `>=0.115` already
    covers it, so `src/requirements.txt` only gains a comment.
  - `scripts/query_review.py` reads `query_tags['lakeboard_kind' | 'lakeboard_env' | 'lakeboard_dataset']` for every
    record and attributes by them first, then by the comment, then by text. Records with a `lakeboard_kind` tag are
    candidates even when their text is masked. The attribution table shows how many records were masked and how many
    carried tags. When most records are masked and fewer than a quarter are tagged, the report and stderr carry a
    warning that names what is missing (an account admin, or membership of `databricks_pii_access`, which an account
    admin creates, or deploying the tagged version). When nothing could be attributed and text was masked, the
    script exits 2.
- **The tag's environment was ignored (P2).** With environments sharing a warehouse, a `--env prod` report counted dev
  and test runs. Now only runs whose tag names `--env` (the `lakeboard_env` tag, or the comment's second field)
  count; runs tagged for another environment are counted apart in the attribution table, by environment. Untagged
  runs matched by text are unchanged, and the report says they carry no environment.
- **Datasets with no runs were missing (P2).** The per-dataset tables now start from every dataset of every
  dashboard enabled for `--env` whose manifest loads (`datasets_for`, leaving out `todo` datasets), showing 0 runs
  and blank figures, and a short "Not run in the window" section lists them. They are left out of the top-5
  headlines.
- Tests: `tests/test_query_review.py` covers the tags (`run_sql`, kinds, sanitising, key rules), attribution by tags
  over comment and text, masked text with and without tags, the warning and exit code, the environment split, and
  datasets with no runs; `tests/test_dashboards.py` checks the usage insert's tags. No network.
