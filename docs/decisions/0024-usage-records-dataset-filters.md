# 0024. Usage records the filters people pick (`data` events)

- **Status:** In progress
- **Date:** 2026-12-02 (proposal on `feature/usage-filters`)
- **Links:** pull request "Usage records dataset filters"

## Context
The optional usage table (`usage_table` in `src/environments.yml`) recorded page events only: `home`, `view`,
`genie_ask` and `genie_feedback`. It said which dashboards people opened, not what they looked at in them.

Choosing what to pre-load (`warm:` lists, decision 0003) or which filter values deserve a pre-built table needs to
know which values people actually pick. Query history can't answer that: a load served from LakeBoard's own cache
runs no query, and shared results are cached for hours, so most loads never reach the warehouse.

## Decision
- **Column.** The usage table gets a nullable `detail STRING` column. The `CREATE TABLE` in
  [OPERATIONS.md](../OPERATIONS.md) "Usage" includes it. A table created before this change needs it added once:
  ```sql
  ALTER TABLE <usage table> ADD COLUMNS (detail STRING COMMENT 'For event = data: the dataset and the filters chosen');
  ```
  Page events write NULL.
- **Event.** `event = 'data'`, `dashboard = <slug>`, `detail = '<dataset id> k=v k=v ...'`: the dataset and the values
  actually bound to its query, after defaults are applied (`data.bind`), sorted by name, with empty values left out,
  control characters turned into spaces, cut at 500 characters. Example: `daily city=sydney`.
- **When.** `GET /api/d/{slug}/data/{id}` (`src/app.py`) calls `usage.record_data` after a successful load of a
  dataset with at least one parameter, whether the result came from the cache or a new query (including a 304).
  Not recorded: datasets without parameters, `auth: app` datasets (they ignore the URL, so the values would only be
  defaults), warming (it never goes through this endpoint), snapshot previews of `todo` datasets, failed loads and
  access refusals.
- **Dedupe.** At most one event per (person, dashboard, detail) per 30 minutes, so Refresh all and repeated loads of
  the same view count once. In memory (`usage._seen`): a lock, the monotonic clock, expired entries swept on each call
  and at most 10,000 entries (the oldest goes first).
- **Never in the way.** Recording only appends to the in-memory queue; the existing batch writer inserts it within a
  minute as the app's service principal. Any error in recording is logged and the data request carries on.
- **Older tables keep working.** If an insert fails because the table has no `detail` column, the app logs the
  `ALTER TABLE` above once, then writes page events without `detail` and drops `data` events until it restarts. So an
  adopter who upgrades before running the `ALTER` loses only the new events, not their page views.
- **Untrusted values.** Values come from the URL. They reach the table only as bound statement parameters
  (`:detail0`, ...), like every other usage column; the SQL text is built only from the fixed column list and
  generated markers.
- **App log.** Every event still writes its `portal.usage` line; `data` lines include `"detail"`. Environments
  without a usage table record events in the app log only.
- **Tests:** `tests/test_usage.py` covers the detail format (sorting, empty values, control characters, truncation),
  the dedupe window and its size limit, the queue and log line, the INSERT (the `detail` column, bound values only),
  the fallback for a table without `detail`, and the endpoint (cache hits recorded once, defaults recorded as bound,
  no event for datasets without parameters, `auth: app` or failed queries, and a usage failure not failing the
  request). The endpoint tests build their own dashboard, so they don't depend on the samples. No network.

## Why
- Warm lists and pre-built tables should follow the values people use. Counting `data` events by filter value over a
  few weeks answers that directly.
- Recording at the endpoint catches cache hits, which are the loads query history can't see.
- Bound values after defaults are what the viewer actually saw, including the default when they didn't pick one.
- A short text column is enough for counting, needs no schema per dashboard, and is readable as it is.

## Limitations
- **One event per filter set per 30 minutes, not per query.** Counts are "person-views of a filter set", not loads or
  queries. Someone who goes back to the same filters within 30 minutes counts once. The dedupe memory is per app
  instance and is lost on restart, so a restart can record a view twice.
- **Every dataset with parameters is recorded**, including drill-downs that pass an id per click (for example a
  `destination_id` picked on a map). Filter on the dataset id at the start of `detail` when counting.
- **`k=v` is not escaped.** A value containing ` name=` would read ambiguously. Filter values are usually names,
  dates and ids, where this doesn't arise.
- **The missing-column fallback** recognises the warehouse's error by the quoted column name (`` `detail` ``). An
  error worded differently is logged and the batch dropped, as for any failed write.
- Events reach the table in batches up to a minute after the load; anything queued when the app stops is lost (as
  for page events).

## Privacy
The same people data as page views: the signed-in email, the dashboard and the time. `detail` holds only the dataset
id and filter values, never query results. A filter value can itself be sensitive (a customer id, a person's name in
a dropdown); if a dashboard has such a filter, restrict access to the usage table accordingly. The table keeps the
access the adopter gave it.

## Querying it
Which cities people pick on World Weather over the last 4 weeks (with the table name you configured):

```sql
SELECT regexp_extract(detail, 'city=(.+?)(?: [a-z_]+=|$)', 1) AS city,
       count(*)                   AS views,
       count(DISTINCT user_email) AS people
FROM main_prod.governance.lakeboard_usage
WHERE event = 'data'
  AND dashboard = 'world-weather'
  AND detail LIKE 'daily %'
  AND event_time >= current_timestamp() - INTERVAL 28 DAYS
GROUP BY ALL
ORDER BY views DESC
```

## Alternatives considered
- **One column per filter, or a map column.** Easier to query, but needs DDL for every new filter or a type change;
  the text is enough for counts.
- **Query history.** Exact for queries, but blind to cache hits, and shared results are cached for hours.
- **Recording every load.** Refresh all and repeated loads would swamp the counts; a 30-minute window is close to
  "a person looked at this".
- **Recording in the browser.** It would need a new endpoint and would trust the page's report of what it loaded.
- **A switch in `src/environments.yml` to turn `data` events on.** The usage table is already opt-in, and the
  missing-column fallback keeps an older table working, so a second switch would add configuration for little gain.

## Changing it later
`DATA_WINDOW`, `MAX_DETAIL` and `MAX_SEEN` in `src/portal/usage.py`; the call and its exclusions in the dataset
endpoint in `src/app.py`.

## Links
- Decision 0003 (caching and warming).
- [OPERATIONS.md](../OPERATIONS.md) "Usage".
- `src/portal/usage.py`, `src/app.py`, `tests/test_usage.py`.
