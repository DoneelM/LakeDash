"""Query review (decision 0023): the query tag, attribution of history records to datasets, and the flag rules.

No network: history records are built by hand."""
from types import SimpleNamespace

from portal import data
from portal.registry import load_all
import scripts.query_review as qr
from scripts.query_review import (GIB, MIB, REDACTED, Match, Run, Targets, Thresholds, attribute, attribute_runs,
                                  datasets_for, flags, pct, pruning_pct, render, targets_for)

DAILY = "-- Trips per day across the whole sample, with fares and distance, for the date range picked.\n" \
        "-- One row per day.\nSELECT to_date(tpep_pickup_datetime) AS day, count(*) AS trips\n" \
        "FROM samples.nyctaxi.trips\nWHERE to_date(tpep_pickup_datetime) BETWEEN :date_from AND :date_to\nGROUP BY 1"
ZIP = "-- Busiest ZIP codes for pickups or dropoffs, top ten each, for the date range picked.\n-- Trips and fares.\n"
TARGETS = {
    "city-trips/daily": DAILY,
    "city-trips/pickups": ZIP + "SELECT pickup_zip AS zip, count(*) AS trips FROM samples.nyctaxi.trips GROUP BY 1",
    "city-trips/dropoffs": ZIP + "SELECT dropoff_zip AS zip, count(*) AS trips FROM samples.nyctaxi.trips GROUP BY 1",
}


# --- the tag --------------------------------------------------------------------------------------------------------

def test_tag_is_one_comment_line_and_cannot_close_early():
    assert data.query_tag("city-trips/daily", "prod") == "/* lakedash:city-trips/daily prod */"
    assert data.query_tag("x*/ DROP TABLE t; /*", "prod") == "/* lakedash:x/DROPTABLEt/ prod */"  # no `*`, no space
    assert data.query_tag("", "dev") == "/* lakedash:other dev */"
    assert data.query_tag("a/b", "*/") == "/* lakedash:a/b / */"
    sql = "SELECT :a AS v"
    assert data.tagged(sql, "city-trips/daily", "test").split("\n", 1) == ["/* lakedash:city-trips/daily test */", sql]


def test_run_sql_sends_the_tagged_statement_with_parameters_unchanged(monkeypatch):
    from databricks.sdk.service.sql import StatementParameterListItem, StatementState

    sent = {}
    reply = SimpleNamespace(
        statement_id="s1", status=SimpleNamespace(state=StatementState.SUCCEEDED, error=None),
        manifest=SimpleNamespace(schema=SimpleNamespace(columns=[SimpleNamespace(name="v")]), truncated=False),
        result=SimpleNamespace(data_array=[["2016-01-01"]], next_chunk_index=None),
    )
    client = SimpleNamespace(statement_execution=SimpleNamespace(execute_statement=lambda **kw: sent.update(kw) or reply))
    monkeypatch.setattr(data, "WAREHOUSE_ID", "wh")
    monkeypatch.setattr(data, "_tag_env", "prod")
    params = [StatementParameterListItem(name="date_from", type="DATE", value="2016-01-01")]
    assert data.run_sql(client, "SELECT :date_from AS v", params, dataset="city-trips/daily")["rows"] == [["2016-01-01"]]
    assert sent["statement"] == "/* lakedash:city-trips/daily prod */\nSELECT :date_from AS v"
    assert sent["parameters"] == params
    assert sent_tags(sent) == {"lakedash_kind": "dataset", "lakedash_env": "prod", "lakedash_dataset": "city-trips/daily"}
    data.run_sql(client, "SELECT * FROM (\nSELECT 1\n) AS lakedash_access LIMIT 0", [], tag="access:city-trips/daily")
    assert sent["statement"].startswith("/* lakedash:access:city-trips/daily prod */\nSELECT * FROM (")
    assert sent_tags(sent) == {"lakedash_kind": "access", "lakedash_env": "prod", "lakedash_dataset": "city-trips/daily"}


def sent_tags(sent: dict) -> dict:
    return {t.key: t.value for t in sent["query_tags"]}


def tags_for(label, env="prod"):
    return {t.key: t.value for t in data.query_tags(label, env)}


def test_query_tags_carry_kind_env_and_dataset():
    assert tags_for("check:city-trips/daily", "dev") == \
        {"lakedash_kind": "check", "lakedash_env": "dev", "lakedash_dataset": "city-trips/daily"}
    assert tags_for("compare:city-trips/daily", "dev")["lakedash_kind"] == "compare"
    assert tags_for("grants", "test") == {"lakedash_kind": "grants", "lakedash_env": "test"}
    assert tags_for("", "prod") == {"lakedash_kind": "other", "lakedash_env": "prod"}
    odd = tags_for("x*/ DROP: " + "a" * 200, "pr od")
    assert odd["lakedash_env"] == "prod"
    assert all(len(v) <= 128 and not set(v) & set(":*, ") for v in odd.values())  # the 128-character tag limit
    for t in data.query_tags("city-trips/daily", "prod"):  # keys must avoid , : - / = . (query tag rules)
        assert not set(t.key) & set(",:-/=.")


def test_every_dataset_still_attributes_when_tagged():
    boards = load_all(env="prod")
    targets = targets_for(boards)
    for d in boards.values():
        for ds in d.datasets.values():
            label = f"{d.slug}/{ds.id}"
            assert attribute(data.tagged(ds.sql, label, "prod"), targets) == Match(label, "tag", env="prod")
            assert attribute(REDACTED, targets, tags_for(label)) == Match(label, "query_tags", env="prod")  # masked
            assert attribute(ds.sql, targets).label == label  # untagged history (before decision 0023)


def test_history_from_before_the_rename_still_attributes():
    """Statements run as LakeBoard carry the old comment and tag names; they count the same (decision 0025)."""
    assert attribute("/* lakeboard:city-trips/daily prod */\nSELECT 1", TARGETS) == Match("city-trips/daily", "tag", env="prod")
    old_tags = {"lakeboard_kind": "dataset", "lakeboard_env": "prod", "lakeboard_dataset": "city-trips/daily"}
    assert attribute(REDACTED, TARGETS, old_tags) == Match("city-trips/daily", "query_tags", env="prod")
    access = "SELECT * FROM (\nSELECT 1\n) AS lakeboard_access LIMIT 0"
    assert attribute(access, TARGETS).kind == attribute(access.replace("lakeboard_", "lakedash_"), TARGETS).kind
    assert "lakeboard_kind" in qr.WHERE and "lakedash_kind" in qr.WHERE


# --- attribution ----------------------------------------------------------------------------------------------------

def test_tagged_statements():
    assert attribute("/* lakedash:city-trips/daily prod */\nSELECT 1", TARGETS) == \
        Match("city-trips/daily", "tag", env="prod")  # the comment's second field is the environment
    assert attribute("/* lakedash:check:city-trips/daily dev */\nSELECT * FROM (x) LIMIT 0", TARGETS) == \
        Match("city-trips/daily", "tag", "check", "dev")
    assert attribute("/* lakedash:compare:city-trips/daily dev */\nSELECT 1", TARGETS).kind == "check"
    assert attribute("/* lakedash:access:city-trips/daily prod */\nSELECT 1", TARGETS) == \
        Match("city-trips/daily", "tag", "probe", "prod")
    assert attribute("/* lakedash:usage prod */\nINSERT INTO x VALUES (1)", TARGETS) == \
        Match("usage", "tag", "other", "prod")
    assert attribute("/* lakedash:grants prod */\nGRANT SELECT ON TABLE a.b.c TO `x`", TARGETS).kind == "other"
    assert attribute("/* lakedash:no-such-board/x prod */\nSELECT 1", TARGETS).kind == "other"  # e.g. a manual test
    assert attribute("/* portal:city-trips/daily prod */\nSELECT 1", TARGETS).label is None  # another project's tag


def test_exact_text_ignores_whitespace():
    assert attribute("  " + DAILY.replace("\n", "\r\n    "), TARGETS) == Match("city-trips/daily", "exact")


def test_older_version_matches_the_most_similar_dataset():
    older = DAILY.replace("count(*) AS trips", "count(*) AS trips, sum(fare_amount) AS fares")
    assert attribute(older, TARGETS) == Match("city-trips/daily", "similar")
    older_comment = DAILY.replace("-- One row per day.", "-- One row per calendar day, weekends included.")
    assert attribute(older_comment, TARGETS) == Match("city-trips/daily", "similar")
    # siblings that share their comment lines are told apart by the rest of the text
    older_p = TARGETS["city-trips/pickups"].replace("count(*) AS trips", "count(DISTINCT vendor_id) AS trips")
    assert attribute(older_p, TARGETS).label == "city-trips/pickups"


def test_check_runs_access_checks_usage_and_other_tools():
    assert attribute(f"SELECT * FROM ({DAILY}) LIMIT 0", TARGETS) == Match("city-trips/daily", "check", "check")
    access = f"SELECT * FROM (\n{DAILY}\n) AS lakedash_access LIMIT 0"
    assert attribute(access, TARGETS) == Match("city-trips/daily", "access", "probe")
    assert attribute(access.replace("\n", "\r\n"), TARGETS) == Match("city-trips/daily", "access", "probe")
    assert attribute("INSERT INTO IDENTIFIER(:usage_table) (a) VALUES (:a0)", TARGETS).label == "usage"
    for other in ("SELECT 1", "SELECT run_id FROM ops.jobs.runs WHERE status = 'x'", "",
                  f"SELECT sum(trips) FROM ({DAILY})"):  # someone wrapping a dataset by hand is not LakeDash
        assert attribute(other, TARGETS).label is None


def test_targets_cover_every_dataset():
    boards = load_all(env="prod")
    targets = targets_for(boards)
    assert isinstance(targets, Targets)
    assert len(targets.norm) == sum(len(d.datasets) for d in boards.values())


# --- statistics and flags -------------------------------------------------------------------------------------------

def run(i=0, **kw) -> Run:
    base = dict(statement_id=f"s{i}", is_app=False, viewer="v", status="FINISHED", total_ms=1_000)
    return Run(**{**base, **kw})


def rules(runs, th=None):
    return {f.rule: f for f in flags(runs, th)}


def test_percentiles_and_pruning():
    assert pct([], 50) == 0
    assert pct([5, 1, 3], 50) == 3
    assert pct(range(1, 101), 95) == 95
    assert pruning_pct(0, 0) is None
    assert pruning_pct(25, 75) == 75


def test_quiet_dataset_trips_nothing():
    assert flags([run(i, read_bytes=10 * MIB, read_files=4, read_rows=1_000, produced_rows=100) for i in range(5)]) == []


def test_poor_pruning_needs_a_big_scan_and_few_files_skipped():
    big = [run(i, read_bytes=2 * GIB, read_files=100, pruned_files=10) for i in range(3)]
    f = rules(big)["poor-pruning"]
    assert "9% of files pruned" in f.detail and len(f.examples) == 3
    assert "poor-pruning" not in rules([run(i, read_bytes=2 * GIB, read_files=10, pruned_files=90) for i in range(3)])
    assert "poor-pruning" not in rules([run(i, read_bytes=100 * MIB, read_files=100) for i in range(3)])


def test_spill_queue_compile_and_slow_rules_list_the_worst_runs_first():
    runs = [run(i, total_ms=1_000 * (i + 1), queue_ms=0) for i in range(19)]
    runs.append(run(99, total_ms=200_000, queue_ms=60_000, compile_ms=20_000, spill_bytes=3 * GIB))
    runs.append(run(98, total_ms=100_000, queue_ms=30_000, compile_ms=9_000, spill_bytes=2 * GIB))
    r = rules(runs)
    assert r["spill"].examples == ["s99", "s98"]
    assert r["queueing"].examples[:2] == ["s99", "s98"]
    assert r["compile"].examples[:2] == ["s99", "s98"]
    assert r["slow-p95"].examples[:2] == ["s99", "s98"]


def test_large_scan_few_rows_out():
    r = rules([run(i, read_rows=200_000_000, produced_rows=50) for i in range(3)])
    assert "scan-few-rows" in r
    assert "scan-few-rows" not in rules([run(i, read_rows=200_000_000, produced_rows=5_000_000) for i in range(3)])


def test_cache_hits_and_failures_are_not_measured():
    slow_cached = [run(i, total_ms=500_000, cached=True) for i in range(5)]
    failed = [run(9, total_ms=500_000, status="FAILED")]
    assert flags(slow_cached + failed) == []
    assert "slow-p95" in rules([run(0, total_ms=40_000)])
    assert "slow-p95" not in rules([run(0, total_ms=40_000)], Thresholds(slow_p95_ms=60_000))


def test_report_counts_people_and_never_names_them():
    access = f"SELECT * FROM (\n{DAILY}\n) AS lakedash_access LIMIT 0"
    texts = {"h1": DAILY, "h2": "SELECT run_id FROM other_tool", "h3": f"SELECT * FROM ({DAILY}) LIMIT 0", "h4": access}
    runs = [("h1", run(1, viewer="hash-a"), "2026-11-20T01:00:00"), ("h1", run(2, viewer="hash-b"), "2026-11-21T01:00:00"),
            ("h1", run(3, viewer="hash-a", is_app=True), "2026-11-21T02:00:00"),
            ("h2", run(4, viewer="hash-c"), "2026-11-22T01:00:00"), ("h3", run(5), "2026-11-22T02:00:00"),
            ("h4", run(6, viewer="hash-b"), "2026-11-22T03:00:00")]
    md = render("prod", "wh", 14, texts, runs, Targets(TARGETS), log_ids={"s1": "city-trips/daily", "zz": "x/y"})
    assert "| Dataset runs attributed | 3 |" in md
    assert "| `check.py` and `compare_snapshot.py` runs, not counted below | 1 |" in md
    assert "| Shared-data access checks (`LIMIT 0`), counted apart | 1 |" in md
    assert "| Not attributed (other tools on the same client, ambiguous, masked or unknown SQL) | 1 |" in md
    assert "2 logged dataset statements, 1 found in history, 1 attributed to the same dataset" in md
    assert "| `city-trips/daily` | 2 / 1 | 2 | 0 | 0 | 1 |" in md  # viewer / app runs, viewers, cache, failed, access
    assert "hash-a" not in md and "@" not in md


def test_report_with_flags_lists_rules_and_examples():
    texts = {"h1": DAILY}
    runs = [("h1", run(i, total_ms=60_000, spill_bytes=2 * GIB), "2026-11-20T01:00:00") for i in range(3)]
    md = render("dev", "wh", 7, texts, runs, TARGETS)
    assert "## Flagged datasets" in md and "| `city-trips/daily` | spill |" in md and "`s0`" in md
    assert "- **slow-p95**:" in md


# --- query tags, masked text, environments and idle datasets (decision 0023, change of 2 Dec 2026) -------------------

def test_query_tags_come_first():
    nl = chr(10)
    # the tags win over a comment and text that name another dataset
    assert attribute("/* lakedash:city-trips/daily dev */" + nl + DAILY, TARGETS, tags_for("city-trips/pickups")) == (
        Match("city-trips/pickups", "query_tags", env="prod"))
    assert attribute(REDACTED, TARGETS, tags_for("check:city-trips/daily", "dev")) == (
        Match("city-trips/daily", "query_tags", "check", "dev"))
    assert attribute(REDACTED, TARGETS, tags_for("compare:city-trips/daily")).kind == "check"
    assert attribute(REDACTED, TARGETS, tags_for("access:city-trips/daily")) == (
        Match("city-trips/daily", "query_tags", "probe", "prod"))
    assert attribute(REDACTED, TARGETS, tags_for("usage")) == Match("usage", "query_tags", "other", "prod")
    assert attribute(REDACTED, TARGETS, tags_for("grants")).kind == "other"
    assert attribute(REDACTED, TARGETS, {"lakedash_kind": "probe", "lakedash_dataset": "city-trips/x"}).kind == "other"
    assert attribute(DAILY, TARGETS, {"team": "x"}) == Match("city-trips/daily", "exact")  # other tools' tags
    assert attribute(REDACTED, TARGETS, {"portal_dataset": "city-trips/daily"}).label is None  # another project's
    assert attribute(REDACTED, TARGETS).label is None


def history(*records):
    """(texts, runs) from (statement text, tags, Run keyword arguments) records, one text hash per distinct text."""
    distinct = sorted({t for t, _, _ in records})
    texts, runs = {}, []
    for i, (text, tags, kw) in enumerate(records):
        h = f"h{distinct.index(text)}"
        texts[h] = text
        runs.append((h, run(i, tags=tags or {}, **kw), f"2026-11-2{i % 10}T01:00:00"))
    return texts, runs


def test_runs_tagged_for_another_environment_are_counted_apart():
    nl = chr(10)
    texts, runs = history(
        (REDACTED, tags_for("city-trips/daily", "prod"), {}),
        (REDACTED, tags_for("city-trips/daily", "dev"), {}),
        (REDACTED, tags_for("access:city-trips/daily", "dev"), {}),
        ("/* lakedash:city-trips/daily test */" + nl + DAILY, None, {}),
        ("/* lakedash:city-trips/daily prod */" + nl + DAILY, None, {}),
        (DAILY, None, {}),  # untagged text: no environment, counted as prod
    )
    a = attribute_runs("prod", texts, runs, TARGETS)
    assert len(a.by_label["city-trips/daily"]) == 3 and not a.access_checks
    assert a.other_env == {"dev": 2, "test": 1}
    assert a.methods == {"query_tags": 1, "tag": 1, "exact": 1}
    md = render("prod", "wh", 14, texts, runs, Targets(TARGETS))
    assert "| Tagged for another environment, not counted below | 3 (dev: 2, test: 1) |" in md
    assert "| `city-trips/daily` | 3 / 0 |" in md
    assert "Runs matched by SQL text carry no environment" in md
    dev = attribute_runs("dev", texts, runs, TARGETS)
    assert len(dev.by_label["city-trips/daily"]) == 2 and dev.access_checks == {"city-trips/daily": 1}
    assert dev.other_env == {"prod": 2, "test": 1}


def test_masked_text_warns_and_tags_still_attribute():
    masked = [(REDACTED, None, {"viewer": f"v{i}"}) for i in range(8)]
    texts, runs = history(*masked, (REDACTED, tags_for("city-trips/daily"), {}))
    a = attribute_runs("prod", texts, runs, TARGETS)
    assert a.redacted == 9 and a.tagged == 1 and a.masked and a.attributed == 1
    md = render("prod", "wh", 14, texts, runs, Targets(TARGETS))
    assert "> **Warning:** Statement text is masked for you: 9 of 9" in md
    assert "databricks_pii_access" in md and "account admin" in md
    assert f"| &nbsp;&nbsp;with statement text masked (`{REDACTED}`) for the reader | 9 |" in md
    # mostly tagged (the tagged app deployed): attributed, no warning
    texts, runs = history(*[(REDACTED, tags_for("city-trips/daily"), {}) for _ in range(5)], (REDACTED, None, {}))
    a = attribute_runs("prod", texts, runs, TARGETS)
    assert not a.masked and a.attributed == 5
    assert "Warning" not in render("prod", "wh", 14, texts, runs, Targets(TARGETS))
    # unmasked text: no warning either
    texts, runs = history((DAILY, None, {}), ("SELECT 1", None, {}))
    assert not attribute_runs("prod", texts, runs, TARGETS).masked


def test_datasets_with_no_runs_are_listed():
    texts, runs = history((DAILY, None, {}))
    md = render("prod", "wh", 14, texts, runs, Targets(TARGETS), datasets=sorted(TARGETS))
    assert "## Not run in the window" in md
    assert "2 of 3 current prod datasets have no attributed run" in md
    assert "- `city-trips/dropoffs`" in md and "- `city-trips/pickups`" in md
    assert "| `city-trips/pickups` | 0 / 0 | 0 | 0 | 0 | 0 | – / – | – / – | – | – | – | – |" in md
    assert "| `city-trips/pickups` | – | – / – | – | – | – | – | – | – |" in md
    assert md.count("`city-trips/pickups`") == 3  # the list and the two tables, not the top-5 headlines
    everything = render("prod", "wh", 14, *history(*[(TARGETS[k], None, {}) for k in TARGETS]), Targets(TARGETS),
                        datasets=sorted(TARGETS))
    assert "Every current prod dataset has at least one attributed run." in everything


def test_datasets_for_lists_every_current_dataset():
    boards = load_all(env="prod")
    labels = datasets_for(boards, "prod")
    assert labels == sorted(labels) and labels
    expected = {f"{d.slug}/{ds.id}" for d in boards.values() if "prod" in d.environments and not d.errors
                for ds in d.datasets.values() if not ds.todo}
    assert set(labels) == expected


def test_fetch_reads_the_tag_columns(monkeypatch):
    calls = []

    def fake_execute(w, warehouse, sql, params):
        calls.append(sql)
        if len(calls) == 1:
            return [["h1", REDACTED, "2"]]
        row = ["s1", "h1", "false", "v", "FINISHED"] + ["1"] * 11 + ["false", "2026-11-20T01:00:00"]
        return [row + ["dataset", "prod", "city-trips/daily"], row + [None, None, None]]

    monkeypatch.setattr(qr, "_execute", fake_execute)
    texts, runs = qr.fetch(None, "wh", 14, "sp", False)
    assert texts == {"h1": REDACTED}
    assert runs[0][1].tags == {"lakedash_kind": "dataset", "lakedash_env": "prod", "lakedash_dataset": "city-trips/daily"}
    assert runs[1][1].tags == {}
    assert "map_contains_key(query_tags, 'lakedash_kind')" in calls[0] and "query_tags['lakedash_dataset']" in calls[1]


def test_main_exits_2_when_masked_text_leaves_nothing_attributed(monkeypatch, capsys):
    import databricks.sdk

    monkeypatch.setattr(databricks.sdk, "WorkspaceClient", lambda profile=None: None)
    texts, runs = history(*[(REDACTED, None, {}) for _ in range(3)])
    monkeypatch.setattr(qr, "fetch", lambda *a: (texts, runs))
    args = ["--env", "prod", "--profile", "p", "--warehouse", "wh", "--app-sp", "sp"]
    assert qr.main(args) == 2
    err = capsys.readouterr().err
    assert "databricks_pii_access" in err and "ERROR" in err
    texts, runs = history((REDACTED, tags_for("city-trips/daily"), {}))
    monkeypatch.setattr(qr, "fetch", lambda *a: (texts, runs))
    assert qr.main(args) == 0
