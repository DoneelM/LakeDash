"""Runs dataset SQL on the SQL warehouse (Statement Execution API) and caches the results."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import date
from uuid import uuid4

from databricks.sdk import WorkspaceClient
from databricks.sdk.service.sql import Disposition, Format, QueryTag, StatementParameterListItem, StatementState

from .registry import Dashboard, Dataset
from .settings import WARM, current_env, now_local, resolve_default

log = logging.getLogger("portal.data")
WAREHOUSE_ID = os.getenv("DATABRICKS_WAREHOUSE_ID", "")
MAX_ROWS = int(os.getenv("PORTAL_MAX_ROWS", "500000"))
WARM_ENABLED = os.getenv("PORTAL_WARM", "1") != "0"  # scripts/run_local.ps1 turns background warming off
QUERY_TIMEOUT = int(os.getenv("PORTAL_QUERY_TIMEOUT", "600"))  # seconds; the statement is cancelled after this

_cache: dict[str, tuple[float, float, dict]] = {}  # key -> (expires, fetched_at, payload)
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
# Every write to _cache and prune's sweep. Reads stay lock-free. A lock-free list(_cache.items()) snapshot is not
# enough: on Python 3.11 it still raised "dictionary changed size during iteration" under concurrent inserts.
_cache_guard = threading.Lock()


class QueryError(Exception):
    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def _store(key: str, entry: tuple[float, float, dict]) -> None:
    with _cache_guard:
        _cache[key] = entry


def _lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


@contextmanager
def _held(key: str):
    while True:
        lock = _lock(key)
        lock.acquire()
        with _locks_guard:
            if _locks.get(key) is lock:
                break
        lock.release()  # prune() dropped it before we acquired; retry with the registered lock
    try:
        yield
    finally:
        lock.release()


def bind(dashboard: Dashboard, ds: Dataset, raw: dict) -> list[StatementParameterListItem]:
    items = []
    for name in ds.params:
        spec = dashboard.params.get(name) or {}
        value = raw.get(name) or resolve_default(spec.get("default"))
        items.append(StatementParameterListItem(
            name=name, type=str(spec.get("type", "STRING")).upper(), value=None if value in (None, "") else str(value),
        ))
    return items


_TAG_UNSAFE = re.compile(r"[^A-Za-z0-9_./:-]")
_tag_env: str | None = None


def _query_env() -> str:
    """The environment named in query tags: current_env(), resolved once; "unknown" if it can't be resolved."""
    global _tag_env
    if _tag_env is None:
        try:
            _tag_env = current_env()
        except ValueError:
            _tag_env = "unknown"
    return _tag_env


def query_tag(label: str, env: str | None = None) -> str:
    """`/* lakedash:<label> <env> */`, the first line of every statement LakeDash runs (decision 0023).

    Query history then shows which dashboard and dataset a statement came from (scripts/query_review.py). Only
    letters, digits and `_ . / : -` are kept, so a label can never close the comment. run_sql also sends the label
    as query tags (query_tags()), which stay readable where the statement text is masked."""
    label = _TAG_UNSAFE.sub("", label or "") or "other"
    env = _TAG_UNSAFE.sub("", env if env is not None else _query_env()) or "unknown"
    return f"/* lakedash:{label} {env} */"


def tagged(sql: str, label: str, env: str | None = None) -> str:
    """sql with the query tag on its own first line. Parameter markers and the SQL itself are unchanged."""
    return query_tag(label, env) + "\n" + sql


_TAG_VALUE_UNSAFE = re.compile(r"[^A-Za-z0-9_./-]")
_KIND_PREFIXES = ("check", "compare", "access")  # `<kind>:<slug>/<dataset>` labels


def query_tags(label: str, env: str | None = None) -> list[QueryTag]:
    """The same label as Statement Execution API query tags (decision 0023, change of 2 Dec 2026).

    `system.query.history.query_tags` keeps them for every reader, while `statement_text` (and with it the comment
    from query_tag) shows `<REDACTED>` to anyone who is not an account admin or in `databricks_pii_access`. Keys:
    `lakedash_kind` (dataset, check, compare, access, usage, grants, ...), `lakedash_env`, and `lakedash_dataset`
    (`<slug>/<dataset>`) for dataset, check, compare and access labels. Values keep only letters, digits and
    `_ . / -`, at most 128 characters (the query tag limit)."""
    label = _TAG_UNSAFE.sub("", label or "") or "other"
    kind, _, rest = label.partition(":")
    if rest and kind in _KIND_PREFIXES:
        dataset = rest
    elif "/" in label:
        kind, dataset = "dataset", label
    else:
        kind, dataset = label, ""

    def clean(value: str, default: str) -> str:
        return _TAG_VALUE_UNSAFE.sub("", value)[:128] or default

    tags = [QueryTag(key="lakedash_kind", value=clean(kind, "other")),
            QueryTag(key="lakedash_env", value=clean(env if env is not None else _query_env(), "unknown"))]
    if dataset:
        tags.append(QueryTag(key="lakedash_dataset", value=clean(dataset, "other")))
    return tags


def run_sql(client: WorkspaceClient, sql: str, params: list[StatementParameterListItem], *, dataset: str = "",
            tag: str = "") -> dict:
    """Runs one statement as `client`. `dataset` (slug/id) is logged and tagged; `tag` labels other statements
    (access checks) in query history without logging them as dataset queries."""
    if not WAREHOUSE_ID:
        raise QueryError("DATABRICKS_WAREHOUSE_ID is not set")
    label = dataset or tag
    sql = tagged(sql, label)
    started = time.monotonic()
    statement_id = None
    outcome = "failed"
    try:
        r = client.statement_execution.execute_statement(
            statement=sql, warehouse_id=WAREHOUSE_ID, parameters=params or None, wait_timeout="30s",
            disposition=Disposition.INLINE, format=Format.JSON_ARRAY, on_wait_timeout=None,
            query_tags=query_tags(label),
        )
        statement_id = r.statement_id
        deadline = time.monotonic() + QUERY_TIMEOUT
        while r.status.state in (StatementState.PENDING, StatementState.RUNNING):
            if time.monotonic() > deadline:
                outcome = "timed_out"
                client.statement_execution.cancel_execution(statement_id)
                raise QueryError(f"Query took longer than {QUERY_TIMEOUT // 60} minutes and was stopped")
            time.sleep(2)
            r = client.statement_execution.get_statement(statement_id)
        if r.status.state != StatementState.SUCCEEDED:
            msg = r.status.error.message if r.status.error else str(r.status.state)
            code = getattr(r.status.error, "error_code", "") if r.status.error else ""
            raise QueryError(msg, getattr(code, "value", code))
        columns = [c.name for c in r.manifest.schema.columns]
        rows = list((r.result and r.result.data_array) or [])
        chunk = r.result
        while chunk is not None and chunk.next_chunk_index is not None and len(rows) < MAX_ROWS:
            chunk = client.statement_execution.get_statement_result_chunk_n(statement_id, chunk.next_chunk_index)
            rows.extend(chunk.data_array or [])
        cut = len(rows) > MAX_ROWS or bool(r.manifest.truncated)
        outcome = "succeeded"
        return {"columns": columns, "rows": rows[:MAX_ROWS], "cut": cut}
    finally:
        if dataset:
            log.info("dataset_query dataset=%s statement_id=%s elapsed_ms=%.0f outcome=%s",
                     dataset, statement_id or "unavailable", (time.monotonic() - started) * 1000, outcome)


def cache_key(dashboard: Dashboard, ds: Dataset, who: str, params: list[StatementParameterListItem]) -> str:
    return json.dumps([dashboard.slug, ds.id, who, [(p.name, p.value) for p in params]])


def fetch(dashboard: Dashboard, ds: Dataset, client: WorkspaceClient, who: str, raw_params: dict, refresh: bool = False,
          bound: list[StatementParameterListItem] | None = None) -> dict:
    """`bound`: parameters already bound by the caller (app.py binds once, so the query and its usage event use the
    same values even across a date boundary for defaults like @today); otherwise they are bound here."""
    if ds.todo:  # not connected yet (decision 0011); app.py serves a local snapshot preview instead, never this
        raise QueryError(f"{ds.id} isn't connected to Databricks yet (todo in dashboard.yml)")
    params = bound if bound is not None else bind(dashboard, ds, raw_params)
    key = cache_key(dashboard, ds, who, params)
    hit = _cache.get(key)
    if hit and not refresh and hit[0] > time.time():
        return {**hit[2], "fetched_at": hit[1], "expires_at": hit[0], "cached": True}
    with _held(key):  # one query per key at a time; others wait and reuse it
        hit = _cache.get(key)
        if hit and not refresh and hit[0] > time.time():
            return {**hit[2], "fetched_at": hit[1], "expires_at": hit[0], "cached": True}
        query_started_at = time.time()
        payload = {**run_sql(client, ds.sql, params, dataset=f"{dashboard.slug}/{ds.id}"),
                   "query_started_at": query_started_at}
        now = time.time()
        # A fresh validator per result: fetched_at can repeat within one clock tick (about 15 ms on Windows), and a
        # repeated ETag would let a client keep a superseded result after a refresh replaced it.
        payload = {**payload, "etag": uuid4().hex}
        _store(key, (now + ds.cache_ttl, now, payload))
        return {**payload, "fetched_at": now, "expires_at": now + ds.cache_ttl, "cached": False}


def prune() -> None:
    now = time.time()
    with _cache_guard:  # writers wait for the sweep, which only touches memory
        for k in [k for k, v in _cache.items() if v[0] < now - 3600]:
            del _cache[k]
    with _locks_guard:  # never a lock whose key is cached or mid-fetch, or fetch() could run one key twice
        for k in [k for k, lock in _locks.items() if k not in _cache and not lock.locked()]:
            del _locks[k]


def data_through(ds: Dataset, payload: dict) -> str | None:
    """Latest valid event date actually returned, separate from when the query was fetched."""
    if not ds.data_through or ds.data_through not in payload.get("columns", []):
        return None
    index = payload["columns"].index(ds.data_through)
    days = []
    for row in payload.get("rows", []):
        try:
            days.append(date.fromisoformat(str(row[index])).isoformat())
        except (ValueError, IndexError, TypeError):
            continue
    return max(days) if days else None


def _warm_slot() -> str | None:
    """The most recent scheduled warm time that has passed today (weekdays only), as 'YYYY-MM-DD HH:MM'."""
    now = now_local()
    if now.weekday() > 4:
        return None
    passed = [t for t in WARM.get("times", []) if t <= now.strftime("%H:%M")]
    return f"{now.date()} {max(passed)}" if passed else None


async def warm_datasets(dashboards: dict[str, Dashboard], app_client_factory, env: str) -> None:
    """Background refresh, as the app's service principal, so readers don't wait on slow sources.

    - auth: app datasets are re-run every cache_ttl.
    - cache: shared datasets with a `warm:` list are re-run for each listed parameter set at the times in
      src/environments.yml. If the service principal can't read the data, the warning is logged and the first
      viewer's own query fills the shared cache instead.
    """
    next_run: dict[str, float] = {}
    scheduled = WARM_ENABLED and env in WARM.get("environments", [])
    started, last_slot = False, _warm_slot()
    while True:
        try:
            prune()
        except Exception:  # a failed prune must not end warming
            log.exception("prune failed")
        for d in dashboards.values():
            for ds in d.datasets.values():
                key = f"{d.slug}/{ds.id}"
                if ds.todo or ds.auth != "app" or not ds.background or next_run.get(key, 0) > time.time():
                    continue
                next_run[key] = time.time() + max(ds.cache_ttl - 300, 300)
                try:
                    await asyncio.to_thread(fetch, d, ds, app_client_factory(), "app", {}, True)
                except Exception as e:  # keep warming the others
                    log.warning("warm %s failed: %s", key, e)
                    next_run[key] = time.time() + 900
        slot = _warm_slot()
        if scheduled and (not started or (slot and slot != last_slot)):
            startup = not started
            started, last_slot = True, slot
            for d in dashboards.values():
                for ds in d.datasets.values():
                    if ds.warm_at == "startup" and not startup:
                        continue
                    for entry in [] if ds.todo else ds.warm:
                        try:
                            await asyncio.to_thread(fetch, d, ds, app_client_factory(), "shared", entry, True)
                        except Exception as e:
                            log.warning("warm %s/%s %s failed: %s", d.slug, ds.id, entry, str(e)[:300])
        await asyncio.sleep(60)
