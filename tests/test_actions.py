"""Dashboard actions (decision 0026): the manifest block, the Lakebase store and the API's checks.

The store tests need a Postgres to write to and are skipped without one: set LAKEDASH_TEST_PG_DSN to a throwaway
database, e.g. postgresql://user@127.0.0.1:5432/postgres. The tests create and drop their own schema-qualified rows
under a random environment name, so they never touch other data in that database."""
import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from portal import access, actions, data
from portal.auth import User
from portal.registry import load_dashboard

SQL = {"rows": "SELECT ticket_id, topic FROM samples.wanderbricks.customer_support_logs"}
ACTIONS = """
actions:
  dataset: rows
  key: ticket_id
  statuses: [new, in_progress, done]
  groups: [support]
  buttons:
    take: {label: Take it, status: in_progress, owner: me}
    done: {label: Done, status: done, note: required}
    reopen: {label: Reopen, status: new, owner: clear, groups: [leads]}
    quiet: {label: Quiet, status: done, note: none}
"""


def manifest(extra: str = ACTIONS) -> str:
    return "title: T\nsection: Other\ngroups: []\ndatasets:\n  rows: {sql: sql/rows.sql}\n" + extra


def board(make_dashboard, extra: str = ACTIONS, slug: str = "worklist"):
    return load_dashboard(make_dashboard(slug, manifest(extra), SQL), env="prod")


# ---------- the actions: block ----------

def test_valid_block_parses(make_dashboard):
    d = board(make_dashboard)
    assert not d.errors, d.errors
    a = d.actions
    assert (a.dataset, a.key, a.statuses, a.groups) == ("rows", "ticket_id", ("new", "in_progress", "done"), ("support",))
    assert a.buttons["take"].owner == "me" and a.buttons["done"].note == "required" and a.buttons["reopen"].groups == ("leads",)


def test_no_block_means_no_actions(make_dashboard):
    d = load_dashboard(make_dashboard("plain", manifest(""), SQL), env="prod")
    assert d.actions is None and not d.errors


@pytest.mark.parametrize("extra, message", [
    ("actions: {dataset: nope, key: ticket_id, statuses: [a, b], groups: [], buttons: {x: {label: X, status: a}}}", "must name a dataset"),
    ("actions: {dataset: rows, key: 'bad key', statuses: [a, b], groups: [], buttons: {x: {label: X, status: a}}}", "key must name"),
    ("actions: {dataset: rows, key: id, statuses: [only], groups: [], buttons: {x: {label: X, status: only}}}", "statuses must list"),
    ("actions: {dataset: rows, key: id, statuses: [a, a], groups: [], buttons: {x: {label: X, status: a}}}", "statuses must list"),
    ("actions: {dataset: rows, key: id, statuses: [a, b], buttons: {x: {label: X, status: a}}}", "groups is required"),
    ("actions: {dataset: rows, key: id, statuses: [a, b], groups: [], buttons: {x: {label: X, status: c}}}", "is not one of actions: statuses"),
    ("actions: {dataset: rows, key: id, statuses: [a, b], groups: [], buttons: {x: {label: X, owner: someone}}}", "owner must be one of"),
    ("actions: {dataset: rows, key: id, statuses: [a, b], groups: [], buttons: {x: {label: X, note: none}}}", "changes nothing"),
    ("actions: {dataset: rows, key: id, statuses: [a, b], groups: [], buttons: {}}", "buttons must list"),
    ("actions: {dataset: rows, key: id, statuses: [a, b], groups: [], buttons: {x: {label: X, status: a}}, sql: 'DELETE'}", "unknown setting"),
])
def test_bad_blocks_are_refused(make_dashboard, extra, message):
    d = board(make_dashboard, extra)
    assert d.actions is None
    assert any(message in e for e in d.errors), d.errors


def test_app_auth_dataset_cannot_carry_actions(make_dashboard):
    text = ("title: T\nsection: Other\ngroups: [g]\ndatasets:\n  rows: {sql: sql/rows.sql, auth: app, groups: [g]}\n"
            "actions: {dataset: rows, key: ticket_id, statuses: [a, b], groups: [], buttons: {x: {label: X, status: b}}}\n")
    d = load_dashboard(make_dashboard("appauth", text, SQL), env="prod")
    assert any("auth: app" in e and "actions" in e for e in d.errors)


def test_may_act_follows_dashboard_and_button_groups(make_dashboard):
    a = board(make_dashboard).actions
    assert not actions.may_act(frozenset({"others"}), a)
    assert actions.may_act(frozenset({"support"}), a, a.buttons["take"])
    assert not actions.may_act(frozenset({"support"}), a, a.buttons["reopen"])
    assert actions.may_act(frozenset({"support", "leads"}), a, a.buttons["reopen"])
    assert not actions.may_act(frozenset({"leads"}), a, a.buttons["reopen"])  # the button narrows, never widens


@pytest.mark.parametrize("value", ["", " x", "x\n", "a" * 201, None, True, 1.5, {"a": 1}])
def test_item_keys_are_checked(value):
    with pytest.raises(actions.ActionProblem):
        actions.clean_item(value)


def test_notes_are_cleaned():
    assert actions.clean_note("  hi\x00 there \n") == "hi there"
    assert actions.clean_note("   ") is None
    with pytest.raises(actions.ActionProblem):
        actions.clean_note("x" * 2001)


# ---------- the Lakebase store (real Postgres) ----------

@pytest.fixture()
def store():
    dsn = os.getenv("LAKEDASH_TEST_PG_DSN")
    if not dsn:
        pytest.skip("set LAKEDASH_TEST_PG_DSN to run the store against Postgres")
    import psycopg
    from psycopg.rows import dict_row
    env = "test-" + uuid.uuid4().hex[:8]
    s = actions.Store(connect=lambda: psycopg.connect(dsn, row_factory=dict_row))
    yield s, env
    with psycopg.connect(dsn) as conn:
        conn.execute("DELETE FROM lakedash.item_state WHERE env = %s", (env,))
        conn.execute("DELETE FROM lakedash.action_log WHERE env = %s", (env,))


def test_store_records_state_and_history(store, make_dashboard):
    s, env = store
    a = board(make_dashboard).actions
    first = s.act(env, "worklist", a, a.buttons["take"], "T-1", "ana@example.com", None, 0)
    assert (first["status"], first["owner"], first["version"]) == ("in_progress", "ana@example.com", 1)
    done = s.act(env, "worklist", a, a.buttons["done"], "T-1", "ben@example.com", "Refunded", 1)
    assert (done["status"], done["owner"], done["note"], done["version"], done["updated_by"]) == (
        "done", "ana@example.com", "Refunded", 2, "ben@example.com")
    again = s.act(env, "worklist", a, a.buttons["reopen"], "T-1", "ben@example.com", None, 2)
    assert (again["status"], again["owner"], again["note"]) == ("new", None, "Refunded")  # a note stays until replaced
    assert s.state(env, "worklist", {"T-1", "T-2"}).keys() == {"T-1"}  # rows nobody touched are left out
    log = s.history(env, "worklist", "T-1")
    assert [x["action"] for x in log] == ["reopen", "done", "take"]
    assert log[1]["actor"] == "ben@example.com" and log[1]["note"] == "Refunded"


def test_store_refuses_a_stale_version(store, make_dashboard):
    s, env = store
    a = board(make_dashboard).actions
    s.act(env, "worklist", a, a.buttons["take"], "T-1", "ana@example.com", None, 0)
    with pytest.raises(actions.ActionProblem) as err:
        s.act(env, "worklist", a, a.buttons["take"], "T-1", "ben@example.com", None, 0)
    assert err.value.status == 409 and err.value.current["owner"] == "ana@example.com"
    assert len(s.history(env, "worklist", "T-1")) == 1  # the refused press left no trace


def test_store_lets_only_one_of_many_simultaneous_first_presses_win(store, make_dashboard):
    s, env = store
    a = board(make_dashboard).actions

    def press(n):
        try:
            return s.act(env, "worklist", a, a.buttons["take"], "T-9", f"p{n}@example.com", None, 0)
        except actions.ActionProblem as e:
            return e.status
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(press, range(8)))
    assert sum(isinstance(r, dict) for r in results) == 1 and results.count(409) == 7
    assert len(s.history(env, "worklist", "T-9")) == 1


def test_store_enforces_note_rules(store, make_dashboard):
    s, env = store
    a = board(make_dashboard).actions
    with pytest.raises(actions.ActionProblem, match="needs a note"):
        s.act(env, "worklist", a, a.buttons["done"], "T-1", "ana@example.com", None, 0)
    with pytest.raises(actions.ActionProblem, match="doesn't take a note"):
        s.act(env, "worklist", a, a.buttons["quiet"], "T-1", "ana@example.com", "hi", 0)


def test_store_keeps_environments_and_dashboards_apart(store, make_dashboard):
    s, env = store
    a = board(make_dashboard).actions
    s.act(env, "worklist", a, a.buttons["take"], "T-1", "ana@example.com", None, 0)
    assert s.state(env, "other", {"T-1"}) == {}
    assert s.state(env + "x", "worklist", {"T-1"}) == {}


# ---------- the API: who may act, and only on rows in their own data ----------

class FakeStore:
    def __init__(self):
        self.calls = []

    def state(self, env, dashboard, items):
        self.calls.append(("state", sorted(items)))
        return {i: {"status": "in_progress", "owner": "x", "note": None, "version": 1, "updated_by": "x", "updated_at": None}
                for i in items if i == "T-1"}

    def history(self, env, dashboard, item, limit=50):
        self.calls.append(("history", item))
        return []

    def act(self, env, dashboard, spec, button, item, actor, note, version):
        self.calls.append(("act", button.id, item, actor, note, version))
        return {"status": button.status or "new", "owner": actor, "note": note, "version": (version or 0) + 1,
                "updated_by": actor, "updated_at": None}


@pytest.fixture()
def api(monkeypatch, make_dashboard):
    import app
    from fastapi.testclient import TestClient
    d = board(make_dashboard)
    user = {"value": User("u1", "ana@example.com", frozenset({"support"}), None)}
    monkeypatch.setattr(app, "board_for", lambda request, slug: (d, user["value"]))
    store = FakeStore()
    monkeypatch.setattr(app, "ACTIONS_STORE", store)
    monkeypatch.setattr(access.SHARED_ACCESS, "check", lambda *a, **kw: None)
    monkeypatch.setattr(data, "fetch", lambda *a, **kw: {"columns": ["ticket_id", "topic"], "rows": [["T-1", "a"], ["T-2", "b"]]})
    return TestClient(app.app), store, user


JSON = {"Content-Type": "application/json"}


def test_state_only_covers_the_viewers_rows(api):
    client, store, _ = api
    r = client.get("/api/d/worklist/actions")
    assert r.status_code == 200
    body = r.json()
    assert body["items"].keys() == {"T-1"} and body["can_act"] and body["enabled"]
    assert store.calls == [("state", ["T-1", "T-2"])]


def test_act_records_the_signed_in_person(api):
    client, store, _ = api
    r = client.post("/api/d/worklist/actions/take", json={"item": "T-2", "version": 0, "actor": "someone@else"}, headers=JSON)
    assert r.status_code == 200, r.text
    assert store.calls[-1] == ("act", "take", "T-2", "ana@example.com", None, 0)


def test_act_refuses_a_row_outside_the_viewers_data(api):
    client, store, _ = api
    r = client.post("/api/d/worklist/actions/take", json={"item": "T-999", "version": 0}, headers=JSON)
    assert r.status_code == 404 and not [c for c in store.calls if c[0] == "act"]


def test_act_refuses_people_outside_the_groups(api):
    client, store, user = api
    user["value"] = User("u2", "eve@example.com", frozenset({"others"}), None)
    assert client.post("/api/d/worklist/actions/take", json={"item": "T-1"}, headers=JSON).status_code == 403
    user["value"] = User("u3", "sam@example.com", frozenset({"support"}), None)
    assert client.post("/api/d/worklist/actions/reopen", json={"item": "T-1"}, headers=JSON).status_code == 403
    assert not [c for c in store.calls if c[0] == "act"]


def test_act_needs_same_origin_json(api):
    client, store, _ = api
    assert client.post("/api/d/worklist/actions/take", content='{"item": "T-1"}', headers={"Content-Type": "text/plain"}).status_code == 415
    r = client.post("/api/d/worklist/actions/take", json={"item": "T-1"}, headers={**JSON, "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    assert not [c for c in store.calls if c[0] == "act"]


def test_unknown_button_and_bad_version(api):
    client, _, _ = api
    assert client.post("/api/d/worklist/actions/delete_all", json={"item": "T-1"}, headers=JSON).status_code == 404
    assert client.post("/api/d/worklist/actions/take", json={"item": "T-1", "version": "1"}, headers=JSON).status_code == 400


def test_a_press_without_a_version_is_refused(api):
    """Leaving the version out would skip the conflict check and let one person overwrite another's change."""
    client, store, _ = api
    for body in ({"item": "T-1"}, {"item": "T-1", "version": None}, {"item": "T-1", "version": -1}, {"item": "T-1", "version": True}):
        assert client.post("/api/d/worklist/actions/take", json=body, headers=JSON).status_code == 400, body
    assert not [c for c in store.calls if c[0] == "act"]


def test_history_only_for_the_viewers_rows(api):
    client, _, _ = api
    assert client.get("/api/d/worklist/actions/history?item=T-1").status_code == 200
    assert client.get("/api/d/worklist/actions/history?item=T-999").status_code == 404


def test_without_lakebase_the_dashboard_says_so(api, monkeypatch):
    import app
    client, _, _ = api
    monkeypatch.setattr(app, "ACTIONS_STORE", None)
    body = client.get("/api/d/worklist/actions").json()
    assert body["enabled"] is False and body["items"] == {} and "set up" in body["message"]
    assert client.post("/api/d/worklist/actions/take", json={"item": "T-1"}, headers=JSON).status_code == 503
