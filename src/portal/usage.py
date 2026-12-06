"""Usage events: always one line in the app log; also rows in the usage table where one is configured
(`usage_table` in src/environments.yml).

Page events (home, view, genie_ask, genie_feedback) have no detail. A `data` event records the dataset a viewer
loaded and its bound filter values (decision 0024), at most once per person, dashboard and detail per 30 minutes.
Rows are written in batches by the app's service principal, which needs MODIFY on the table
(scripts/grant_app_access.py). A failed write is logged and dropped; it never affects a page.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import threading
import time

from databricks.sdk.service.sql import StatementParameterListItem, StatementState

from .data import query_tags, tagged
from .settings import USAGE_TABLES

log = logging.getLogger("portal.usage")
TABLE_NAME_RE = re.compile(r"^[A-Za-z_]\w*\.[A-Za-z_]\w*\.[A-Za-z_]\w*$")
COLUMNS = ("event_time", "event", "environment", "dashboard", "user_email", "detail")
MAX_BATCH = 200
MAX_QUEUE = 5000
MAX_DETAIL = 500  # characters; the whole detail is cut here
DATA_WINDOW = 30 * 60  # seconds: one data event per (person, dashboard, detail) in this window
MAX_SEEN = 10_000  # dedupe entries kept; the oldest goes first when full
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
ADD_DETAIL = "ALTER TABLE {table} ADD COLUMNS (detail STRING COMMENT 'For event = data: the dataset and the filters chosen')"

_queue: list[tuple] = []
_guard = threading.Lock()
# (user, dashboard, detail) -> when it may be recorded again, on the monotonic clock. Every entry gets the same
# window, so insertion order is expiry order: expired entries are popped from the front.
_seen: dict[tuple[str, str, str], float] = {}
_seen_guard = threading.Lock()
_now = time.monotonic  # replaced in tests
_no_detail: set[str] = set()  # usage tables found without the detail column (created before decision 0024)


def table_for(env: str) -> str | None:
    name = USAGE_TABLES.get(env)
    if name and not TABLE_NAME_RE.fullmatch(name):
        raise ValueError(f"usage_table for {env} must be catalog.schema.table, got {name!r}")
    return name


def record(event: str, env: str, user_email: str, dashboard: str | None = None, detail: str | None = None) -> None:
    now = dt.datetime.now(dt.timezone.utc)
    line = {"event": event, "env": env, "user": user_email, "ts": round(now.timestamp()), "dashboard": dashboard}
    if detail is not None:
        line["detail"] = detail
    log.info(json.dumps(line))
    if table_for(env):
        with _guard:
            if len(_queue) < MAX_QUEUE:
                _queue.append((now.strftime("%Y-%m-%d %H:%M:%S"), event, env, dashboard, user_email, detail))


def data_detail(dataset_id: str, params: dict) -> str:
    """`<dataset> k=v k=v ...`: bound values sorted by name, empty ones left out, cut at MAX_DETAIL characters.

    Values come from the URL, so they are untrusted text: control characters become spaces, and the result only
    ever goes into the table as a bound statement parameter."""
    parts = [dataset_id]
    for name, value in sorted(params.items()):
        text = _CONTROL.sub(" ", "" if value is None else str(value)).strip()
        if text:
            parts.append(f"{name}={text}")
    return " ".join(parts)[:MAX_DETAIL]


def record_data(env: str, user_email: str, dashboard: str, dataset_id: str, params: dict) -> bool:
    """A `data` event for a viewer's dataset load, unless the same one was recorded in the last DATA_WINDOW seconds.

    Returns whether it was recorded. Memory only, so it never waits on Databricks."""
    detail = data_detail(dataset_id, params)
    key = (user_email, dashboard, detail)
    with _seen_guard:
        now = _now()  # read after the lock is held
        while _seen:  # expired entries, oldest first (insertion order = expiry order)
            first = next(iter(_seen))
            if _seen[first] > now:
                break
            del _seen[first]
        if _seen.get(key, 0) > now:  # checked before any eviction, so a repeat is never recorded twice
            return False
        _seen.pop(key, None)  # re-insert at the end
        while len(_seen) >= MAX_SEEN:  # full: make room for this new key by dropping the oldest
            del _seen[next(iter(_seen))]
        _seen[key] = now + DATA_WINDOW
    record("data", env, user_email, dashboard, detail)
    return True


def _missing_detail(message: str) -> bool:
    """The insert failed because the table has no `detail` column (an older usage table)."""
    return "`detail`" in message.lower()


def _insert(client, warehouse_id: str, table: str, rows: list[tuple], env: str | None = None) -> None:
    """Writes rows of COLUMNS. A table without the `detail` column (created before decision 0024) still gets the page
    events: the first failure is logged with the ALTER TABLE to run, and until the app restarts `data` events are
    dropped and the other rows are written without `detail`."""
    if not TABLE_NAME_RE.fullmatch(table):
        raise ValueError("Usage table must be a catalog.schema.table name")
    if table in _no_detail:
        _write(client, warehouse_id, table, [row[:-1] for row in rows if row[1] != "data"], COLUMNS[:-1], env)
        return
    try:
        _write(client, warehouse_id, table, rows, COLUMNS, env)
    except Exception as e:
        if not _missing_detail(str(e)):
            raise
        _no_detail.add(table)
        log.warning("usage table %s has no detail column, so data events are dropped until it is added and the app "
                    "restarts. Run once: %s", table, ADD_DETAIL.format(table=table))
        _insert(client, warehouse_id, table, rows, env)


def _write(client, warehouse_id: str, table: str, rows: list[tuple], columns: tuple[str, ...], env: str | None = None) -> None:
    if not rows:
        return
    params = [StatementParameterListItem(name="usage_table", type="STRING", value=table)]
    values = []
    for i, row in enumerate(rows):
        values.append("(" + ", ".join(f":{c}{i}" for c in columns) + ")")
        for col, value in zip(columns, row, strict=True):
            params.append(StatementParameterListItem(name=f"{col}{i}", type="TIMESTAMP" if col == "event_time" else "STRING", value=value))
    # Only the fixed column list and generated parameter markers build SQL text.
    sql = "INSERT INTO IDENTIFIER(:usage_table) (" + ", ".join(columns) + ") VALUES " + ", ".join(values)
    sql = tagged(sql, "usage", env)  # labelled in query history (decision 0023)
    r = client.statement_execution.execute_statement(statement=sql, warehouse_id=warehouse_id, parameters=params,
                                                  wait_timeout="50s", query_tags=query_tags("usage", env))
    deadline = time.time() + 120
    while r.status.state in (StatementState.PENDING, StatementState.RUNNING) and time.time() < deadline:
        time.sleep(2)
        r = client.statement_execution.get_statement(r.statement_id)
    if r.status.state != StatementState.SUCCEEDED:
        raise RuntimeError(r.status.error.message if r.status.error else str(r.status.state))


async def flush_loop(app_client_factory, warehouse_id: str, env: str) -> None:
    table = table_for(env)
    if not table or not warehouse_id:
        return
    while True:
        await asyncio.sleep(60)
        with _guard:
            batch, _queue[:] = _queue[:MAX_BATCH], _queue[MAX_BATCH:]
        if not batch:
            continue
        try:
            await asyncio.to_thread(_insert, app_client_factory(), warehouse_id, table, batch, env)
        except Exception as e:  # usage is best-effort
            log.warning("could not write %d usage rows to %s: %s", len(batch), table, str(e)[:300])
