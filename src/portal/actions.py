"""Dashboard actions (decision 0026): the state people record against rows, kept in Lakebase (Postgres).

Unity Catalog stays read-only. The only writes LakeDash makes go here, through buttons declared in dashboard.yml, and
app.py checks every read and write against the viewer's own query result, so people only see or change the state of
rows Unity Catalog lets them read.

The app writes as its own service principal; the person who acted is recorded from their verified sign-in, never
from anything the browser sends. Every change appends to `lakedash.action_log`; `lakedash.item_state` holds the
current state with a version number, so two people changing the same row at once can't overwrite each other.

Connection, in order:
- LAKEDASH_PG_DSN: a full connection string, for local runs and tests only.
- PGHOST, PGUSER (and PGDATABASE, PGPORT) from the app's Lakebase resource, plus LAKEBASE_ENDPOINT
  (projects/<p>/branches/<b>/endpoints/<e>); the password is an OAuth token generated for the app, renewed hourly.
Neither set = actions are off in this environment; dashboards still load and show their buttons disabled.
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from .registry import Actions, Button

ITEM_MAX_LEN = 200
NOTE_MAX_LEN = 2000
HISTORY_LIMIT = 50
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")  # control characters other than tab and newline

DDL = """
CREATE SCHEMA IF NOT EXISTS lakedash;
CREATE TABLE IF NOT EXISTS lakedash.item_state (
  env        text        NOT NULL,
  dashboard  text        NOT NULL,
  item       text        NOT NULL,
  status     text        NOT NULL,
  owner      text,
  note       text,
  version    integer     NOT NULL,
  updated_by text        NOT NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (env, dashboard, item)
);
CREATE TABLE IF NOT EXISTS lakedash.action_log (
  id         bigserial   PRIMARY KEY,
  env        text        NOT NULL,
  dashboard  text        NOT NULL,
  item       text        NOT NULL,
  action     text        NOT NULL,
  status     text        NOT NULL,
  owner      text,
  note       text,
  actor      text        NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS action_log_item ON lakedash.action_log (env, dashboard, item, created_at DESC);
"""


class ActionProblem(Exception):
    """A request we refuse, with a message for the person. `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400, current: dict | None = None):
        super().__init__(message)
        self.status = status
        self.current = current


def clean_item(value) -> str:
    """A row's key as text. Numbers arrive as strings from the query result, so the page sends them as text too."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ActionProblem("item must be the row's key, as text")
    item = str(value)
    if not item or len(item) > ITEM_MAX_LEN or _CONTROL.search(item) or item != item.strip():
        raise ActionProblem(f"item must be 1 to {ITEM_MAX_LEN} characters with no control characters")
    return item


def clean_note(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ActionProblem("note must be text")
    note = _CONTROL.sub("", value).strip()
    if len(note) > NOTE_MAX_LEN:
        raise ActionProblem(f"Keep the note under {NOTE_MAX_LEN} characters")
    return note or None


def may_act(groups: frozenset[str], actions: Actions, button: Button | None = None) -> bool:
    """Members of actions.groups ([] = everyone who can open the dashboard), and of the button's groups if it has any."""
    if actions.groups and not groups & set(actions.groups):
        return False
    return not (button and button.groups and not groups & set(button.groups))


def _iso(v) -> str | None:
    return v.isoformat() if isinstance(v, datetime) else v


def _state_row(row: dict) -> dict:
    return {"status": row["status"], "owner": row["owner"], "note": row["note"], "version": row["version"],
            "updated_by": row["updated_by"], "updated_at": _iso(row["updated_at"])}


@dataclass
class Store:
    """Reads and writes action state. `connect()` returns a new psycopg connection (dict rows)."""
    connect: Callable
    _ready: bool = field(default=False, init=False)  # the schema exists (created once per process)
    _guard: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def _conn(self):
        conn = self.connect()
        if not self._ready:
            with self._guard:
                if not self._ready:
                    with conn.transaction():
                        conn.execute(DDL)
                    self._ready = True
        return conn

    def state(self, env: str, dashboard: str, items: set[str]) -> dict[str, dict]:
        """Current state of the given rows. Rows nobody has acted on are left out (they're in the first status)."""
        if not items:
            return {}
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT item, status, owner, note, version, updated_by, updated_at FROM lakedash.item_state "
                "WHERE env = %s AND dashboard = %s AND item = ANY(%s)", (env, dashboard, list(items))).fetchall()
        return {r["item"]: _state_row(r) for r in rows}

    def history(self, env: str, dashboard: str, item: str, limit: int = HISTORY_LIMIT) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT action, status, owner, note, actor, created_at FROM lakedash.action_log "
                "WHERE env = %s AND dashboard = %s AND item = %s ORDER BY created_at DESC, id DESC LIMIT %s",
                (env, dashboard, item, limit)).fetchall()
        return [{**r, "created_at": _iso(r["created_at"])} for r in rows]

    def act(self, env: str, dashboard: str, actions: Actions, button: Button, item: str, actor: str,
            note: str | None, expect_version: int | None) -> dict:
        """Applies one button to one row in a single transaction. `expect_version` is the version the person saw
        (0 = no record yet); a different current version means someone else changed the row first: 409."""
        if button.note == "required" and not note:
            raise ActionProblem(f"{button.label} needs a note")
        if button.note == "none" and note:
            raise ActionProblem(f"{button.label} doesn't take a note")
        with self._conn() as conn, conn.transaction():
            row = conn.execute(
                "SELECT status, owner, note, version, updated_by, updated_at FROM lakedash.item_state "
                "WHERE env = %s AND dashboard = %s AND item = %s FOR UPDATE", (env, dashboard, item)).fetchone()
            current = _state_row(row) if row else {"status": actions.statuses[0], "owner": None, "note": None,
                                                   "version": 0, "updated_by": None, "updated_at": None}
            if expect_version is not None and expect_version != current["version"]:
                raise ActionProblem("Someone else changed this just now. Check the latest and try again.", 409, current)
            status = button.status or current["status"]
            owner = actor if button.owner == "me" else None if button.owner == "clear" else current["owner"]
            new_note = note if note is not None else current["note"]
            if row:
                saved = conn.execute(
                    "UPDATE lakedash.item_state SET status = %s, owner = %s, note = %s, version = version + 1, "
                    "updated_by = %s, updated_at = now() WHERE env = %s AND dashboard = %s AND item = %s "
                    "RETURNING status, owner, note, version, updated_by, updated_at",
                    (status, owner, new_note, actor, env, dashboard, item)).fetchone()
            else:
                saved = conn.execute(
                    "INSERT INTO lakedash.item_state (env, dashboard, item, status, owner, note, version, updated_by) "
                    "VALUES (%s, %s, %s, %s, %s, %s, 1, %s) ON CONFLICT DO NOTHING "
                    "RETURNING status, owner, note, version, updated_by, updated_at",
                    (env, dashboard, item, status, owner, new_note, actor)).fetchone()
                if saved is None:  # someone created the row between our read and our insert
                    raise ActionProblem("Someone else changed this just now. Check the latest and try again.", 409)
            conn.execute(
                "INSERT INTO lakedash.action_log (env, dashboard, item, action, status, owner, note, actor) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", (env, dashboard, item, button.id, status, owner, note, actor))
        return _state_row(saved)


# ---------- connection from the environment ----------

_token: tuple[str, float] | None = None
_token_guard = threading.Lock()
TOKEN_RENEW = 40 * 60  # Lakebase tokens last an hour; renew well before that


def configured() -> bool:
    return bool(os.getenv("LAKEDASH_PG_DSN") or (os.getenv("PGHOST") and os.getenv("PGUSER") and os.getenv("LAKEBASE_ENDPOINT")))


def _password(client_factory) -> str:
    global _token
    with _token_guard:
        if _token is None or time.monotonic() > _token[1]:
            cred = client_factory().postgres.generate_database_credential(endpoint=os.environ["LAKEBASE_ENDPOINT"])
            _token = (cred.token or "", time.monotonic() + TOKEN_RENEW)
        return _token[0]


def store_from_env(client_factory) -> Store | None:
    """The Lakebase store for this app, or None when actions aren't set up here. `client_factory` returns the app's
    own WorkspaceClient (its service principal), which is what generates the database password."""
    if not configured():
        return None
    import psycopg  # only needed where actions are set up
    from psycopg.rows import dict_row

    dsn = os.getenv("LAKEDASH_PG_DSN")
    if dsn:
        return Store(connect=lambda: psycopg.connect(dsn, row_factory=dict_row, connect_timeout=10))

    def connect():
        return psycopg.connect(
            host=os.environ["PGHOST"], port=int(os.getenv("PGPORT", "5432")), dbname=os.getenv("PGDATABASE", "databricks_postgres"),
            user=os.environ["PGUSER"], password=_password(client_factory), sslmode=os.getenv("PGSSLMODE", "require"),
            row_factory=dict_row, connect_timeout=10, application_name="lakedash")
    return Store(connect=connect)
