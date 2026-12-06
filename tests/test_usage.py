"""Usage `data` events: which filters people pick (decision 0024).

No network: run_sql is replaced by a fake and the dashboard is built in the test, so nothing depends on PORTAL_ENV,
DATABRICKS_HOST or the sample dashboards.
"""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import app as portal_app
from portal import data, usage
from portal.auth import User
from portal.registry import Dataset

VIEWER = User(key="u1", email="someone@example.com", groups=frozenset(), client=None)


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(usage, "_now", c)
    monkeypatch.setattr(usage, "_seen", {})
    monkeypatch.setattr(usage, "_queue", [])
    monkeypatch.setattr(usage, "_no_detail", set())
    return c


# --- the detail text ---

def test_detail_is_sorted_with_empty_values_left_out():
    params = {"date_to": "2016-01-31", "borough": "Queens", "zip": None, "date_from": "2016-01-01", "x": ""}
    assert usage.data_detail("daily", params) == "daily borough=Queens date_from=2016-01-01 date_to=2016-01-31"
    assert usage.data_detail("daily", {}) == "daily"


def test_detail_keeps_spaces_drops_control_characters_and_is_cut():
    assert usage.data_detail("daily", {"borough": "Staten Island"}) == "daily borough=Staten Island"
    assert usage.data_detail("daily", {"borough": "a\r\nb\x00c\t"}) == "daily borough=a b c"
    assert usage.data_detail("daily", {"borough": " \n "}) == "daily"  # only whitespace: left out
    long = usage.data_detail("daily", {"borough": "x" * 2000})
    assert len(long) == usage.MAX_DETAIL and long.startswith("daily borough=xxx")


# --- dedupe ---

def test_same_filters_recorded_once_per_window(clock, monkeypatch):
    recorded = []
    monkeypatch.setattr(usage, "record", lambda *a, **k: recorded.append(a))
    params = {"borough": "Queens"}
    assert usage.record_data("prod", "a@example.com", "city-trips", "daily", params) is True
    clock.t += usage.DATA_WINDOW - 1
    assert usage.record_data("prod", "a@example.com", "city-trips", "daily", params) is False
    # a different person, filter value or dashboard is a new event
    assert usage.record_data("prod", "b@example.com", "city-trips", "daily", params) is True
    assert usage.record_data("prod", "a@example.com", "city-trips", "daily", {"borough": "Bronx"}) is True
    assert usage.record_data("prod", "a@example.com", "other", "daily", params) is True
    clock.t += 1  # the first one's window has passed
    assert usage.record_data("prod", "a@example.com", "city-trips", "daily", params) is True
    assert recorded[0] == ("data", "prod", "a@example.com", "city-trips", "daily borough=Queens")
    assert len(recorded) == 5


def test_dedupe_memory_is_pruned_and_bounded(clock, monkeypatch):
    monkeypatch.setattr(usage, "record", lambda *a, **k: None)
    monkeypatch.setattr(usage, "MAX_SEEN", 3)
    for i in range(3):
        usage.record_data("prod", f"u{i}@example.com", "city-trips", "daily", {})
    usage.record_data("prod", "u3@example.com", "city-trips", "daily", {})  # full: the oldest goes
    assert [k[0] for k in usage._seen] == ["u1@example.com", "u2@example.com", "u3@example.com"]
    clock.t += usage.DATA_WINDOW
    usage.record_data("prod", "u4@example.com", "city-trips", "daily", {})  # the expired ones are swept
    assert [k[0] for k in usage._seen] == ["u4@example.com"]


def test_data_event_is_logged_and_queued_with_its_detail(clock, caplog, monkeypatch):
    monkeypatch.setattr(usage, "USAGE_TABLES", {"prod": "main.governance.lakedash_usage"})
    with caplog.at_level("INFO", logger="portal.usage"):
        usage.record_data("prod", "a@example.com", "city-trips", "daily", {"borough": "Queens"})
    assert '"event": "data"' in caplog.text and '"detail": "daily borough=Queens"' in caplog.text
    assert usage._queue[0][1:] == ("data", "prod", "city-trips", "a@example.com", "daily borough=Queens")
    usage.record("view", "prod", "a@example.com", "city-trips")  # page events: no detail
    assert usage._queue[1][1:] == ("view", "prod", "city-trips", "a@example.com", None)


# --- the INSERT ---

def fake_client(fail_with=None):
    """A Statement Execution client that records each call; `fail_with` fails the first statement with that message."""
    calls = []

    def execute_statement(**kw):
        calls.append(kw)
        if fail_with and len(calls) == 1:
            error = SimpleNamespace(message=fail_with)
            return SimpleNamespace(statement_id="x", status=SimpleNamespace(state=usage.StatementState.FAILED, error=error))
        return SimpleNamespace(statement_id="x", status=SimpleNamespace(state=usage.StatementState.SUCCEEDED, error=None))

    return SimpleNamespace(statement_execution=SimpleNamespace(execute_statement=execute_statement)), calls


def test_insert_binds_detail_and_puts_no_value_in_the_sql(clock):
    client, calls = fake_client()
    evil = "daily borough=x'); DROP TABLE y; --"
    usage._insert(client, "wh", "main.governance.lakedash_usage",
                  [("2026-12-02 01:00:00", "data", "prod", "city-trips", "a@example.com", evil),
                   ("2026-12-02 01:00:05", "view", "prod", "city-trips", "a@example.com", None)])
    statement = calls[0]["statement"]
    tag, _, insert = statement.partition(chr(10))  # the query tag is the first line (decision 0023)
    assert tag.startswith("/* lakedash:usage ")
    assert insert.startswith("INSERT INTO IDENTIFIER(:usage_table) "
                             "(event_time, event, environment, dashboard, user_email, detail) VALUES")
    assert ":detail0" in statement and ":detail1" in statement
    assert "DROP" not in statement and "borough" not in statement
    params = {p.name: p for p in calls[0]["parameters"]}
    assert params["detail0"].value == evil and params["detail0"].type == "STRING"
    assert params["detail1"].value is None
    assert len(calls[0]["parameters"]) == 1 + 2 * len(usage.COLUMNS)


def test_a_table_without_detail_keeps_page_events_and_says_how_to_fix_it(clock, caplog):
    table = "main.governance.lakedash_usage"
    client, calls = fake_client("[UNRESOLVED_COLUMN.WITH_SUGGESTION] A column with name `detail` cannot be resolved.")
    rows = [("2026-12-02 01:00:00", "data", "prod", "city-trips", "a@example.com", "daily borough=Queens"),
            ("2026-12-02 01:00:05", "view", "prod", "city-trips", "a@example.com", None)]
    with caplog.at_level("WARNING", logger="portal.usage"):
        usage._insert(client, "wh", table, rows)
    assert f"ALTER TABLE {table} ADD COLUMNS (detail STRING" in caplog.text
    retry = calls[1]
    assert "detail" not in retry["statement"] and ":event1" not in retry["statement"]  # only the view row
    assert [p.value for p in retry["parameters"] if p.name == "event0"] == ["view"]
    usage._insert(client, "wh", table, rows[:1])  # remembered: a batch of data events only writes nothing
    assert len(calls) == 2


def test_other_insert_failures_still_raise(clock):
    client, calls = fake_client("[TABLE_OR_VIEW_NOT_FOUND] The table cannot be found.")
    with pytest.raises(RuntimeError, match="TABLE_OR_VIEW_NOT_FOUND"):
        usage._insert(client, "wh", "main.governance.lakedash_usage",
                      [("2026-12-02 01:00:05", "view", "prod", "city-trips", "a@example.com", None)])
    assert usage._no_detail == set()


# --- the data endpoint ---

def board():
    params = {"borough": {"type": "STRING", "default": "Manhattan"}, "date_from": {"type": "DATE", "default": "2016-01-01"},
              "date_to": {"type": "DATE", "default": "2016-02-29"}}
    sets = {
        "daily": Dataset(id="daily", title="Daily", params=["borough", "date_from", "date_to"], cache_ttl=60, auth="user",
                         sql="SELECT 1 AS n WHERE :borough IS NOT NULL AND :date_from <= :date_to"),
        "zones": Dataset(id="zones", title="Zones", sql="SELECT 1 AS n", params=[], cache_ttl=60, auth="user"),
        "by_app": Dataset(id="by_app", title="Read by the app", sql="SELECT 1 AS n WHERE :borough IS NOT NULL",
                          params=["borough"], cache_ttl=60, auth="app"),
    }
    return SimpleNamespace(slug="trips", params=params, datasets=sets)


@pytest.fixture
def api(monkeypatch, clock):
    b = board()
    monkeypatch.setattr(portal_app, "board_for", lambda *a: (b, VIEWER))
    monkeypatch.setattr(portal_app, "ENV", "prod")
    monkeypatch.setattr(portal_app, "app_client", lambda: object())
    monkeypatch.setattr(data, "_cache", {})
    monkeypatch.setattr(data, "run_sql", lambda client, sql, params, **kw: {"columns": ["n"], "rows": [["1"]], "cut": False})
    recorded = []
    monkeypatch.setattr(usage, "record", lambda *a, **k: recorded.append(a))
    return TestClient(portal_app.app), recorded, b


def test_viewer_loads_record_bound_filters_once_cache_hit_or_not(api):
    http, recorded, _ = api
    url = "/api/d/trips/data/daily?borough=Queens&date_from=2016-01-01&date_to=2016-01-31&nope=1"
    first = http.get(url)
    assert first.status_code == 200 and first.json()["cached"] is False
    assert recorded == [("data", "prod", VIEWER.email, "trips", "daily borough=Queens date_from=2016-01-01 date_to=2016-01-31")]
    assert http.get(url).json()["cached"] is True  # a cache hit, which query history never sees
    assert http.get(url + "&refresh=1").status_code == 200  # Refresh all: the same filters, within the window
    assert len(recorded) == 1
    http.get("/api/d/trips/data/daily?borough=Bronx&date_from=2016-01-01&date_to=2016-01-31")
    assert recorded[-1][-1] == "daily borough=Bronx date_from=2016-01-01 date_to=2016-01-31"


def test_defaults_are_recorded_as_bound(api):
    http, recorded, _ = api
    http.get("/api/d/trips/data/daily")
    assert recorded[-1][-1] == "daily borough=Manhattan date_from=2016-01-01 date_to=2016-02-29"


def test_datasets_without_parameters_and_app_reads_are_not_recorded(api):
    http, recorded, _ = api
    assert http.get("/api/d/trips/data/zones").status_code == 200  # no parameters
    assert http.get("/api/d/trips/data/by_app?borough=Queens").status_code == 200  # auth: app ignores the URL
    assert recorded == []


def test_failed_query_is_not_recorded(api, monkeypatch):
    http, recorded, _ = api

    def fail(*a, **k):
        raise data.QueryError("warehouse unavailable")

    monkeypatch.setattr(data, "run_sql", fail)
    assert http.get("/api/d/trips/data/daily?borough=Queens").status_code == 502
    assert recorded == []


def test_usage_failure_never_fails_the_data_request(api, monkeypatch):
    http, _, _ = api

    def broken(*a, **k):
        raise RuntimeError("usage is broken")

    monkeypatch.setattr(usage, "record_data", broken)
    r = http.get("/api/d/trips/data/daily?borough=Queens")
    assert r.status_code == 200 and r.json()["rows"] == [["1"]]


def test_a_repeat_of_the_oldest_entry_is_not_recorded_again_when_full(clock, monkeypatch):
    """Review finding (PR #47): at capacity the oldest entry was evicted before the duplicate check."""
    monkeypatch.setattr(usage, "_seen", {})
    monkeypatch.setattr(usage, "MAX_SEEN", 2)
    monkeypatch.setattr(usage, "record", lambda *a, **k: None)
    assert usage.record_data("prod", "a@example.com", "city-trips", "daily", {}) is True
    assert usage.record_data("prod", "b@example.com", "city-trips", "daily", {}) is True  # now full
    assert usage.record_data("prod", "a@example.com", "city-trips", "daily", {}) is False  # the oldest, still in window
    assert usage.record_data("prod", "c@example.com", "city-trips", "daily", {}) is True  # new: evicts the oldest
    assert len(usage._seen) == 2


def test_query_and_usage_event_use_the_same_bound_values(api, monkeypatch):
    """Review finding (PR #47): binding twice could log a different @today-style default than the one queried."""
    http, recorded, _ = api
    values = iter(["2016-01-01", "2016-01-02"])  # a second bind would see a different date
    real_bind = data.bind

    def moving_bind(d, ds, raw):
        items = real_bind(d, ds, raw)
        stamp = next(values)
        for p in items:
            if p.name == "date_from" and not raw.get("date_from"):
                p.value = stamp
        return items
    monkeypatch.setattr(data, "bind", moving_bind)
    seen = []
    real_fetch = data.fetch
    monkeypatch.setattr(data, "fetch", lambda *a: seen.append([p.value for p in a[6] if p.name == "date_from"]) or real_fetch(*a))
    assert http.get("/api/d/trips/data/daily?borough=Queens").status_code == 200
    assert seen == [["2016-01-01"]]
    assert recorded[-1][-1] == "daily borough=Queens date_from=2016-01-01 date_to=2016-02-29"
