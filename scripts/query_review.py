"""Query review: how each LakeDash dataset performs on the SQL warehouse, from system.query.history (decision 0023).

    python scripts/query_review.py --env prod --profile <p> --warehouse <id> --days 14 --out usage/query-review-<date>.md

Read-only: two SELECTs on system.query.history and one read of the app (to find its service principal). Needs SELECT
on system.query.history and CAN USE on the warehouse. Rows arrive about an hour after a query runs.

Each history record is matched to a dataset by, in order: the query tags LakeDash sends with every statement
(`lakedash_dataset`, `lakedash_env`, `lakedash_kind`); the `/* lakedash:<slug>/<dataset> <env> */` comment on its
first line; the dataset's SQL text (whitespace ignored); or, for an older version of the SQL, the most similar dataset
text sharing a long prefix. Only runs tagged for `--env` are counted; runs tagged for another environment are counted
apart, and runs matched by text alone carry no environment. `check.py` and `compare_snapshot.py` runs and the
shared-data access checks (`... AS lakedash_access LIMIT 0`) are counted apart. People are counted, never named: the
query hashes `executed_by` with a random salt before it leaves the warehouse.

Statement text is `<REDACTED>` unless the reader is an account admin or in the `databricks_pii_access` account group.
Query tags are not masked, so tagged runs are attributed either way; untagged (older) runs need the unmasked text. The
report warns when most records are masked and few are tagged, and the script exits 2 when masked text left nothing
attributed.

The flags approximate Databricks' Query Profile "performance insights", which have no API. Open the listed
statement IDs in Query History -> Query Profile to see the insights themselves (and "Optimize with Genie Code").
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import os
import re
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

# App names per environment, as in databricks.yml (app_name), the same as scripts/grant_app_access.py. Use --app if
# you renamed them, or --app-sp to give the service principal directly.
APPS = {"dev": "lakedash-dev", "test": "lakedash-test", "prod": "lakedash"}
GIB = 1024 ** 3
MIB = 1024 ** 2

# --- attribution --------------------------------------------------------------------------------------------------

# Statements from before the rename (decision 0025) say lakeboard; both names are read, so older history still counts.
TAG_RE = re.compile(r"^\s*/\*\s*lake(?:dash|board):(\S+)\s+(\S+)\s*\*/")
# portal/access.py: the shared-data access check, the dataset's SQL wrapped on lines of its own.
ACCESS_RE = re.compile(r"^\s*SELECT \* FROM \(\n(.*)\n\) AS lake(?:dash|board)_access LIMIT 0\s*$", re.DOTALL | re.IGNORECASE)
CHECK_RE = re.compile(r"^\s*SELECT \* FROM \((.*)\)\s+LIMIT 0\s*$", re.DOTALL | re.IGNORECASE)  # scripts/check.py
USAGE_RE = re.compile(r"^INSERT INTO IDENTIFIER\(:usage_table\)", re.IGNORECASE)  # portal/usage.py
SCRIPT_PREFIXES = ("check:", "compare:")  # scripts/check.py and scripts/compare_snapshot.py
KIND_KEY, ENV_KEY, DATASET_KEY = "lakedash_kind", "lakedash_env", "lakedash_dataset"  # query tags (portal/data.py)
OLD_TAG_PREFIX = "lakeboard_"  # the tags' name before the rename (decision 0025)
REDACTED = "<REDACTED>"  # statement_text for readers without account admin or databricks_pii_access
MIN_FIRST_LINE = 40  # or the same first `--` comment line, at least this long
MIN_PREFIX = 60  # characters of normalised text an older version must share with today's SQL
MIN_RATIO = 0.6  # and at least this similar overall
TIE_MARGIN = 0.02  # a runner-up this close makes the match ambiguous


@dataclass(frozen=True)
class Match:
    label: str | None  # "<slug>/<dataset>", "usage", ... ; None = not attributed
    method: str  # query_tags, tag (the comment), exact, similar, check, access, ambiguous, none
    kind: str = "dataset"  # dataset, check (scripts), probe (access checks), other
    env: str | None = None  # the environment a tag names; None for text matches, which carry none


def normalise(sql: str) -> str:
    """SQL with all whitespace runs collapsed to one space, so formatting differences don't matter."""
    return " ".join((sql or "").split())


def first_comment(sql: str) -> str:
    """The first line when it is a `--` comment (many dataset files start with one), else ""."""
    line = (sql or "").lstrip().split("\n", 1)[0].strip()
    return line if line.startswith("--") else ""


class Targets:
    """Every dataset LakeDash can run: {"<slug>/<dataset>": SQL}, with the normalised text and first comment line."""

    def __init__(self, sqls: dict[str, str]):
        self.norm = {label: normalise(sql) for label, sql in sqls.items()}
        self.first = {label: first_comment(sql) for label, sql in sqls.items()}
        self.slugs = {label.split("/", 1)[0] for label in sqls}


def datasets_for(boards, env: str) -> list[str]:
    """Every current `<slug>/<dataset>` for env: dashboards enabled there whose manifests load without errors, leaving
    out `todo` datasets (never queried)."""
    return sorted(f"{d.slug}/{ds.id}" for d in boards.values() if env in d.environments and not d.errors
                  for ds in d.datasets.values() if not ds.todo)


def targets_for(boards) -> Targets:
    """Targets for every dataset, labelled as LakeDash tags them. The SQL is the environment's (catalogs swapped)."""
    return Targets({f"{d.slug}/{ds.id}": ds.sql for d in boards.values() for ds in d.datasets.values()})


def _common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _by_text(raw: str, targets: Targets) -> Match:
    text = normalise(raw)
    if not text:
        return Match(None, "none", "other")
    for label, sql in targets.norm.items():
        if text == sql:
            return Match(label, "exact")
    first = first_comment(raw)
    candidates = [label for label, sql in targets.norm.items()
                  if _common_prefix(text, sql) >= min(MIN_PREFIX, len(sql))
                  or (len(first) >= MIN_FIRST_LINE and first == targets.first[label])]
    if not candidates:
        return Match(None, "none", "other")
    scored = sorted(((difflib.SequenceMatcher(None, text, targets.norm[label], autojunk=False).ratio(), label)
                     for label in candidates), reverse=True)
    best_ratio, best = scored[0]
    if best_ratio < MIN_RATIO:
        return Match(None, "none", "other")
    if len(scored) > 1 and best_ratio - scored[1][0] < TIE_MARGIN:
        return Match(None, "ambiguous", "other")
    return Match(best, "similar")


def _labelled(label: str, method: str, env: str | None, targets: Targets) -> Match:
    """A Match for a LakeDash label (`<slug>/<dataset>`, `check:...`, `compare:...`, `access:...`, `usage`, ...)."""
    for prefix in SCRIPT_PREFIXES:
        if label.startswith(prefix):
            return Match(label[len(prefix):], method, "check", env)
    if label.startswith("access:"):
        return Match(label[len("access:"):], method, "probe", env)
    if "/" in label and label.split("/", 1)[0] in targets.slugs:
        return Match(label, method, "dataset", env)
    return Match(label, method, "other", env)  # usage, grants, or a dashboard this checkout doesn't have


def attribute_tags(tags: dict | None, targets: Targets | dict[str, str]) -> Match | None:
    """The Match for a record's query tags, or None when it carries no LakeDash tags."""
    if isinstance(targets, dict):
        targets = Targets(targets)
    tags = tags or {}
    old = lambda key: tags.get(OLD_TAG_PREFIX + key.split("_", 1)[1])  # noqa: E731
    kind, dataset, env = (tags.get(KIND_KEY) or old(KIND_KEY), tags.get(DATASET_KEY) or old(DATASET_KEY),
                          tags.get(ENV_KEY) or old(ENV_KEY))
    if not (kind or dataset):
        return None
    if dataset and kind in ("check", "compare", "access"):
        return _labelled(f"{kind}:{dataset}", "query_tags", env, targets)
    if dataset and kind in (None, "dataset"):
        return _labelled(dataset, "query_tags", env, targets)
    return _labelled(kind or "other", "query_tags", env, targets)


def attribute(statement: str, targets: Targets | dict[str, str], tags: dict | None = None) -> Match:
    """Which dataset a history record belongs to (see the module docstring for the order)."""
    if isinstance(targets, dict):
        targets = Targets(targets)
    by_tags = attribute_tags(tags, targets)
    if by_tags:
        return by_tags
    tag = TAG_RE.match(statement or "")
    if tag:
        return _labelled(tag.group(1), "tag", tag.group(2), targets)
    if USAGE_RE.match(normalise(statement)):
        return Match("usage", "text", "other")
    access = ACCESS_RE.match((statement or "").replace("\r\n", "\n"))
    if access:
        inner = _by_text(access.group(1), targets)
        if inner.label:
            return Match(inner.label, "access", "probe")
    wrapped = CHECK_RE.match(statement or "")
    if wrapped:
        inner = _by_text(wrapped.group(1), targets)
        if inner.label:
            return Match(inner.label, "check", "check")
    return _by_text(statement or "", targets)


# --- statistics and flags -----------------------------------------------------------------------------------------

@dataclass
class Run:
    statement_id: str
    is_app: bool
    viewer: str  # a salted hash of executed_by, never the name
    status: str
    total_ms: float = 0
    queue_ms: float = 0  # waiting_at_capacity_duration_ms: the warehouse was full
    startup_ms: float = 0  # waiting_for_compute_duration_ms: the warehouse was starting
    compile_ms: float = 0
    exec_ms: float = 0
    read_bytes: float = 0
    read_files: float = 0
    pruned_files: float = 0
    read_rows: float = 0
    produced_rows: float = 0
    spill_bytes: float = 0
    cached: bool = False
    tags: dict = field(default_factory=dict)  # LakeDash's query tags on this record, {} if none

    @property
    def measured(self) -> bool:
        """Counts toward timing and scan figures: finished and not answered from the result cache."""
        return self.status == "FINISHED" and not self.cached


def pct(values, p: float) -> float:
    """Nearest-rank percentile (p in 0..100); 0 for no values."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return 0.0
    k = max(1, -(-len(vals) * p // 100))  # ceil
    return float(vals[int(min(k, len(vals))) - 1])


def pruning_pct(read_files: float, pruned_files: float) -> float | None:
    """Share of files skipped by data skipping; None when nothing was read from files."""
    total = (read_files or 0) + (pruned_files or 0)
    return None if total <= 0 else 100.0 * (pruned_files or 0) / total


@dataclass
class Thresholds:
    big_scan_bytes: float = 1 * GIB  # median bytes read that makes pruning matter
    poor_pruning_pct: float = 50.0  # below this share of files skipped
    spill_bytes: float = 1 * MIB  # any run spilling at least this much
    queue_p95_ms: float = 10_000  # waiting at capacity
    compile_p95_ms: float = 5_000
    scan_rows: float = 10_000_000  # median rows read ...
    out_ratio: float = 0.001  # ... with at most this share of them produced
    slow_p95_ms: float = 30_000


@dataclass
class Flag:
    rule: str
    detail: str
    examples: list[str] = field(default_factory=list)


RULES = {
    "poor-pruning": "Poor file pruning on a large scan: filter on the table's clustering or partition columns directly "
                    "(not through a join), or ask for the table to be clustered on the filtered column",
    "spill": "Spill to disk: memory ran out (big joins, sorts or aggregations); reduce rows earlier or use a bigger "
             "warehouse",
    "queueing": "Long queueing: the warehouse was at capacity; spread warm-up runs or raise max clusters",
    "compile": "Long compilation: deep view stacks or very long SQL; simplify or pre-build a view",
    "scan-few-rows": "Large scan, few rows out: a selective filter is not used for skipping, or the result is an "
                     "aggregate a pre-aggregated table could serve",
    "slow-p95": "Slow p95: one in twenty runs takes longer than this",
}


def flags(runs: list[Run], th: Thresholds | None = None) -> list[Flag]:
    """The rules a dataset trips, each with up to three example statement IDs (worst first)."""
    th = th or Thresholds()
    m = [r for r in runs if r.measured]
    if not m:
        return []
    out: list[Flag] = []

    def worst(pred, key) -> list[str]:
        return [r.statement_id for r in sorted((r for r in m if pred(r)), key=key, reverse=True)[:3]]

    med_bytes = pct([r.read_bytes for r in m], 50)
    prune = pruning_pct(sum(r.read_files for r in m), sum(r.pruned_files for r in m))
    if med_bytes >= th.big_scan_bytes and prune is not None and prune < th.poor_pruning_pct:
        out.append(Flag("poor-pruning", f"median {fmt_bytes(med_bytes)} read, {prune:.0f}% of files pruned",
                        worst(lambda r: r.read_bytes >= th.big_scan_bytes, lambda r: r.read_bytes)))
    spilled = [r for r in m if r.spill_bytes >= th.spill_bytes]
    if spilled:
        out.append(Flag("spill", f"{len(spilled)} of {len(m)} runs spilled, up to {fmt_bytes(max(r.spill_bytes for r in spilled))}",
                        worst(lambda r: r.spill_bytes >= th.spill_bytes, lambda r: r.spill_bytes)))
    q95 = pct([r.queue_ms for r in m], 95)
    if q95 >= th.queue_p95_ms:
        out.append(Flag("queueing", f"p95 {fmt_s(q95)} waiting at capacity",
                        worst(lambda r: r.queue_ms > 0, lambda r: r.queue_ms)))
    c95 = pct([r.compile_ms for r in m], 95)
    if c95 >= th.compile_p95_ms:
        out.append(Flag("compile", f"p95 {fmt_s(c95)} compiling", worst(lambda r: True, lambda r: r.compile_ms)))
    med_rows = pct([r.read_rows for r in m], 50)
    med_out = pct([r.produced_rows for r in m], 50)
    if med_rows >= th.scan_rows and med_out <= med_rows * th.out_ratio:
        out.append(Flag("scan-few-rows", f"median {fmt_n(med_rows)} rows read for {fmt_n(med_out)} out",
                        worst(lambda r: r.read_rows >= th.scan_rows, lambda r: r.read_rows)))
    t95 = pct([r.total_ms for r in m], 95)
    if t95 >= th.slow_p95_ms:
        out.append(Flag("slow-p95", f"p95 {fmt_s(t95)}", worst(lambda r: True, lambda r: r.total_ms)))
    return out


# --- formatting ---------------------------------------------------------------------------------------------------

def fmt_bytes(b: float | None) -> str:
    if b is None:
        return "–"
    for unit, size in (("TiB", 1024 ** 4), ("GiB", GIB), ("MiB", MIB), ("KiB", 1024)):
        if b >= size:
            return f"{b / size:.1f} {unit}"
    return f"{b:.0f} B"


def fmt_s(ms: float | None) -> str:
    if ms is None:
        return "–"
    s = ms / 1000
    return f"{s / 60:.1f} min" if s >= 120 else f"{s:.1f} s"


def fmt_n(n: float | None) -> str:
    if n is None:
        return "–"
    for unit, size in (("bn", 1e9), ("m", 1e6), ("k", 1e3)):
        if n >= size:
            return f"{n / size:.1f}{unit}"
    return f"{n:.0f}"


def fmt_pct(p: float | None) -> str:
    return "–" if p is None else f"{p:.0f}%"


def _by_env(counts: Counter) -> str:
    """" (dev: 3, test: 1)" for a non-empty count by environment, else ""."""
    return f" ({', '.join(f'{e}: {n}' for e, n in sorted(counts.items()))})" if counts else ""


# --- fetching -----------------------------------------------------------------------------------------------------

WHERE = """
FROM system.query.history
WHERE compute.warehouse_id = :warehouse
  AND start_time >= timestampadd(DAY, -:days, current_timestamp())
  AND (statement_text LIKE '/* lakedash:%' OR statement_text LIKE '/* lakeboard:%'
       OR map_contains_key(query_tags, 'lakedash_kind') OR map_contains_key(query_tags, 'lakeboard_kind')
       OR executed_by = :app_sp
       OR (statement_type = 'SELECT' AND client_driver LIKE 'DatabricksSqlExecApi%'{client_filter}))
"""
TEXTS_SQL = "SELECT sha2(statement_text, 256) AS h, any_value(statement_text) AS t, count(*) AS n" + WHERE + "GROUP BY 1"
RUNS_SQL = """SELECT statement_id, sha2(statement_text, 256) AS h, executed_by = :app_sp AS is_app,
  sha2(concat(executed_by, :salt), 256) AS viewer, execution_status, total_duration_ms, waiting_at_capacity_duration_ms,
  waiting_for_compute_duration_ms, compilation_duration_ms, execution_duration_ms, read_bytes, read_files, pruned_files,
  read_rows, produced_rows, spilled_local_bytes, from_result_cache, start_time,
  coalesce(query_tags['lakedash_kind'], query_tags['lakeboard_kind']) AS tag_kind,
  coalesce(query_tags['lakedash_env'], query_tags['lakeboard_env']) AS tag_env,
  coalesce(query_tags['lakedash_dataset'], query_tags['lakeboard_dataset']) AS tag_dataset""" + WHERE


def _execute(w, warehouse: str, sql: str, params: list) -> list[list]:
    from databricks.sdk.service.sql import Disposition, Format, StatementState

    r = w.statement_execution.execute_statement(statement=sql, warehouse_id=warehouse, parameters=params,
                                                wait_timeout="50s", disposition=Disposition.INLINE,
                                                format=Format.JSON_ARRAY)
    deadline = time.time() + 900
    while r.status.state in (StatementState.PENDING, StatementState.RUNNING):
        if time.time() > deadline:
            w.statement_execution.cancel_execution(r.statement_id)
            raise RuntimeError("query history read took longer than 15 minutes")
        time.sleep(3)
        r = w.statement_execution.get_statement(r.statement_id)
    if r.status.state != StatementState.SUCCEEDED:
        raise RuntimeError(r.status.error.message if r.status.error else str(r.status.state))
    rows = list((r.result and r.result.data_array) or [])
    chunk = r.result
    while chunk is not None and chunk.next_chunk_index is not None:
        chunk = w.statement_execution.get_statement_result_chunk_n(r.statement_id, chunk.next_chunk_index)
        rows.extend(chunk.data_array or [])
    return rows


def _f(v) -> float:
    return float(v) if v not in (None, "") else 0.0


def fetch(w, warehouse: str, days: int, app_sp: str, all_clients: bool) -> tuple[dict[str, str], list[tuple[str, Run, str]]]:
    """({text hash: statement text}, [(text hash, Run, start time)])."""
    from databricks.sdk.service.sql import StatementParameterListItem as P

    client_filter = "" if all_clients else " AND coalesce(client_application, '') IN ('unknown', '')"
    params = [P(name="warehouse", value=warehouse), P(name="days", value=str(days), type="INT"),
              P(name="app_sp", value=app_sp)]
    texts = {h: t for h, t, _ in _execute(w, warehouse, TEXTS_SQL.format(client_filter=client_filter), params)}
    salt = os.urandom(16).hex()  # viewer hashes can't be matched to anything outside this run
    rows = _execute(w, warehouse, RUNS_SQL.format(client_filter=client_filter),
                    params + [P(name="salt", value=salt)])
    runs = []
    for (sid, h, is_app, viewer, status, total, queue, startup, comp, exe, rbytes, rfiles, pfiles, rrows, prows,
         spill, cached, start, tag_kind, tag_env, tag_dataset) in rows:
        tags = {k: v for k, v in ((KIND_KEY, tag_kind), (ENV_KEY, tag_env), (DATASET_KEY, tag_dataset)) if v}
        runs.append((h, Run(sid, str(is_app).lower() == "true", viewer, status or "", _f(total), _f(queue), _f(startup),
                            _f(comp), _f(exe), _f(rbytes), _f(rfiles), _f(pfiles), _f(rrows), _f(prows), _f(spill),
                            str(cached).lower() == "true", tags), start or ""))
    return texts, runs


def app_log_ids(path: str) -> dict[str, str]:
    """{statement_id: dataset} from `dataset_query` lines in a saved app log (databricks apps logs ...)."""
    out = {}
    pattern = re.compile(r"dataset_query dataset=(\S+) statement_id=(\S+)")
    for line in Path(path).read_text(encoding="utf-8", errors="replace").splitlines():
        m = pattern.search(line)
        if m and m.group(2) != "unavailable":
            out[m.group(2)] = m.group(1)
    return out


# --- attribution of every record -----------------------------------------------------------------------------------

@dataclass
class Attribution:
    """Every candidate record attributed for one environment."""
    matches: list[Match]  # one per run, in order
    by_label: dict[str, list[Run]]  # dataset runs for this environment
    access_checks: Counter  # {dataset: access checks} for this environment
    kinds: Counter  # dataset, check, probe, other, unattributed, ambiguous (this environment and untagged only)
    methods: Counter  # how the dataset runs were attributed
    other_env: Counter  # {environment: records} tagged for another environment
    redacted: int  # records whose statement text the reader sees as <REDACTED>
    tagged: int  # records carrying LakeDash's query tags (any environment)

    @property
    def attributed(self) -> int:
        return sum(self.methods.values())

    @property
    def masked(self) -> bool:
        """Most records are masked and few carry query tags: the report can't see most of LakeDash's runs."""
        total = len(self.matches)
        return total > 0 and self.redacted * 2 > total and self.tagged * 4 < total


def attribute_runs(env: str, texts: dict[str, str], runs: list[tuple[str, Run, str]],
                   targets: Targets | dict[str, str]) -> Attribution:
    if isinstance(targets, dict):
        targets = Targets(targets)
    by_text = {h: attribute(t, targets) for h, t in texts.items()}
    none = Match(None, "none", "other")
    a = Attribution([], {}, Counter(), Counter(), Counter(), Counter(), 0, 0)
    for h, run, _ in runs:
        m = attribute_tags(run.tags, targets) or by_text.get(h, none)
        a.matches.append(m)
        a.redacted += texts.get(h) == REDACTED
        a.tagged += bool(run.tags)
        if m.label and m.env is not None and m.env != env:
            a.other_env[m.env] += 1  # tagged for another environment that shares the warehouse
            continue
        a.kinds[m.kind if m.label else ("ambiguous" if m.method == "ambiguous" else "unattributed")] += 1
        if m.label and m.kind == "dataset":
            a.methods[m.method] += 1
            a.by_label.setdefault(m.label, []).append(run)
        elif m.label and m.kind == "probe":
            a.access_checks[m.label] += 1
    return a


def masked_warning(a: Attribution) -> str:
    return (f"Statement text is masked for you: {a.redacted} of {len(a.matches)} candidate records show "
            f"`{REDACTED}` and only {a.tagged} carry LakeDash's query tags, so untagged runs can't be matched to "
            f"datasets. Unmasked text needs an account admin, or membership of the `databricks_pii_access` account "
            f"group (an account admin creates it and adds people). Runs from a LakeDash version that sends query "
            f"tags are attributed without it: deploy that version, or have someone with that access run this report "
            f"for older runs.")


# --- report -------------------------------------------------------------------------------------------------------

def render(env: str, warehouse: str, days: int, texts: dict[str, str], runs: list[tuple[str, Run, str]],
           targets: Targets | dict[str, str], th: Thresholds | None = None, log_ids: dict[str, str] | None = None,
           datasets: list[str] | None = None, attribution: Attribution | None = None) -> str:
    """The markdown report. `datasets` (datasets_for) lists every current dataset, so ones with no runs show too."""
    th = th or Thresholds()
    a = attribution or attribute_runs(env, texts, runs, targets)
    by_label, access_checks, kinds, methods = a.by_label, a.access_checks, a.kinds, a.methods
    starts = [s for _, _, s in runs if s]
    unattributed = kinds["unattributed"] + kinds["ambiguous"]
    # Unmatched records written like dataset files (a leading `--` comment): the likeliest LakeDash runs that were missed.
    commented = sum(1 for (h, _, _), m in zip(runs, a.matches, strict=True)
                    if not m.label and first_comment(texts.get(h, "")))
    sp_unattributed = sum(1 for (_, r, _), m in zip(runs, a.matches, strict=True) if r.is_app and not m.label)

    L = [f"# Query review: {env}, last {days} days",
         "",
         f"Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC by `scripts/query_review.py` from "
         f"`system.query.history`, warehouse `{warehouse}`"
         + (f", statements from {min(starts)[:16]} to {max(starts)[:16]} UTC." if starts else "."),
         "People are counted, never named. Timing and scan figures leave out failed runs and result-cache hits.",
         "The flags approximate Databricks' performance insights; open an example statement ID in Query History, then "
         "Query Profile, to see the insights themselves (and \"Optimize with Genie Code\"). Decision 0023 explains how "
         "to validate and apply a recommendation.",
         ""]
    if a.masked:
        L += [f"> **Warning:** {masked_warning(a)}", ""]
    L += ["## Attribution",
          "",
          "| Records | Count |",
          "|---|---:|",
          f"| Candidate records (tagged, the app's service principal, or Statement Execution API `SELECT`s from an "
          f"unnamed client) | {len(runs)} |",
          f"| &nbsp;&nbsp;with statement text masked (`{REDACTED}`) for the reader | {a.redacted} |",
          f"| &nbsp;&nbsp;carrying LakeDash's query tags | {a.tagged} |",
          f"| Tagged for another environment, not counted below | "
          f"{sum(a.other_env.values())}{_by_env(a.other_env)} |",
          f"| Dataset runs attributed | {a.attributed} |",
          f"| &nbsp;&nbsp;by query tags (`lakedash_dataset`) | {methods['query_tags']} |",
          f"| &nbsp;&nbsp;by `/* lakedash:... */` comment | {methods['tag']} |",
          f"| &nbsp;&nbsp;by identical SQL text | {methods['exact']} |",
          f"| &nbsp;&nbsp;by similar text (an older version of the SQL) | {methods['similar']} |",
          f"| `check.py` and `compare_snapshot.py` runs, not counted below | {kinds['check']} |",
          f"| Shared-data access checks (`LIMIT 0`), counted apart | {kinds['probe']} |",
          f"| Other LakeDash statements (page-view inserts, grants, tags naming no known dashboard) | {kinds['other']} |",
          f"| Not attributed (other tools on the same client, ambiguous, masked or unknown SQL) | {unattributed} |",
          f"| &nbsp;&nbsp;of which run by the app's service principal | {sp_unattributed} |",
          f"| &nbsp;&nbsp;of which start with a `--` comment, like dataset files (possible misses) | {commented} |",
          f"| &nbsp;&nbsp;of which ambiguous between datasets | {kinds['ambiguous']} |",
          ""]
    if methods["exact"] or methods["similar"]:
        L += [f"Runs matched by SQL text carry no environment. If another environment runs the same SQL on this "
              f"warehouse, its untagged runs are counted here as {env}.", ""]
    if log_ids is not None:
        by_sid = {r.statement_id: m for (_, r, _), m in zip(runs, a.matches, strict=True)}
        found = [sid for sid in log_ids if sid in by_sid]
        agree = [sid for sid in found if by_sid[sid].label == log_ids[sid]]
        L += [f"Cross-check with the app log: {len(log_ids)} logged dataset statements, {len(found)} found in history, "
              f"{len(agree)} attributed to the same dataset.", ""]

    stats = []
    current = list(datasets or [])
    for label in sorted(set(by_label) | set(current)):
        rs = by_label.get(label, [])
        m = [r for r in rs if r.measured]
        viewer = [r for r in m if not r.is_app]
        app = [r for r in m if r.is_app]
        stats.append({
            "label": label, "runs": len(rs), "viewer_runs": sum(1 for r in rs if not r.is_app),
            "app_runs": sum(1 for r in rs if r.is_app), "viewers": len({r.viewer for r in rs if not r.is_app}),
            "failed": sum(1 for r in rs if r.status != "FINISHED" and not r.cached),
            "cache": sum(1 for r in rs if r.cached), "access": access_checks[label], "total_ms": sum(r.total_ms for r in m),
            "bytes": sum(r.read_bytes for r in m), "t50": pct([r.total_ms for r in m], 50),
            "v50": pct([r.total_ms for r in viewer], 50) if viewer else None,
            "v95": pct([r.total_ms for r in viewer], 95) if viewer else None,
            "a50": pct([r.total_ms for r in app], 50) if app else None,
            "a95": pct([r.total_ms for r in app], 95) if app else None,
            "q95": pct([r.queue_ms for r in m], 95), "s95": pct([r.startup_ms for r in m], 95),
            "c95": pct([r.compile_ms for r in m], 95),
            "b50": pct([r.read_bytes for r in m], 50), "prune": pruning_pct(sum(r.read_files for r in m), sum(r.pruned_files for r in m)),
            "files50": pct([r.read_files for r in m], 50), "pruned50": pct([r.pruned_files for r in m], 50),
            "rows50": pct([r.read_rows for r in m], 50), "out50": pct([r.produced_rows for r in m], 50),
            "spill": max((r.spill_bytes for r in m), default=0), "measured": len(m),
            "rowsmax": max((r.read_rows for r in m), default=0),
            "flags": flags(rs, th),
        })
        if not m:  # no measured run (none at all, or only failures and cache hits): blank, not zero
            stats[-1].update({k: None for k in ("t50", "q95", "s95", "c95", "b50", "files50", "pruned50", "rows50",
                                                "out50", "spill", "rowsmax")})
            if not rs:
                stats[-1].update(total_ms=None, bytes=None)
    ran = [s for s in stats if s["runs"]]

    def top(key, per_run, title, value):
        rows = sorted(ran, key=lambda s: s[key] or 0, reverse=True)[:5]
        out = [f"### {title}", "", "| Dataset | Runs (viewer / app) | Total | Median per run |", "|---|---:|---:|---:|"]
        for s in rows:
            out.append(f"| `{s['label']}` | {s['viewer_runs']} / {s['app_runs']} | {value(s[key])} | {value(s[per_run])} |")
        return out + [""]

    L += ["## Headlines", ""]
    L += top("total_ms", "t50", "Top 5 by total time (sum of run durations)", fmt_s)
    L += top("bytes", "b50", "Top 5 by bytes read", fmt_bytes)

    flagged = [s for s in stats if s["flags"]]
    L += ["## Flagged datasets", ""]
    if not flagged:
        L += ["Nothing tripped a rule.", ""]
    else:
        L += ["| Dataset | Rule | Detail | Example statement IDs |", "|---|---|---|---|"]
        for s in sorted(flagged, key=lambda s: s["total_ms"] or 0, reverse=True):
            for f in s["flags"]:
                L.append(f"| `{s['label']}` | {f.rule} | {f.detail} | {'<br>'.join(f'`{x}`' for x in f.examples)} |")
        L += ["", "Rules:", ""]
        for rule, text in RULES.items():
            L.append(f"- **{rule}**: {text}.")
        L += ["", f"Thresholds: big scan {fmt_bytes(th.big_scan_bytes)} median with under {th.poor_pruning_pct:.0f}% of "
              f"files pruned; spill at least {fmt_bytes(th.spill_bytes)}; queue p95 {fmt_s(th.queue_p95_ms)}; compile "
              f"p95 {fmt_s(th.compile_p95_ms)}; at least {fmt_n(th.scan_rows)} rows read (median) with at most "
              f"{th.out_ratio:.1%} out; total p95 {fmt_s(th.slow_p95_ms)}.", ""]

    idle = [label for label in current if not by_label.get(label)]
    L += ["## Not run in the window", ""]
    if not current:
        L += ["No list of current datasets was given.", ""]
    elif not idle:
        L += [f"Every current {env} dataset has at least one attributed run.", ""]
    else:
        L += [f"{len(idle)} of {len(current)} current {env} datasets have no attributed run: nobody opened them, "
              f"no warm-up ran them, or their runs could not be attributed (see the attribution table).", ""]
        L += [f"- `{label}`" for label in idle] + [""]

    L += ["## Every dataset", "",
          "Viewer runs run as the signed-in person; app runs are the service principal (warming and `auth: app`). "
          "Access checks are the `LIMIT 0` checks shared datasets run as each reader (decision 0013).", "",
          "### Runs and time", "",
          "| Dataset | Runs (viewer / app) | Viewers | Cache hits | Failed | Access checks | Viewer p50 / p95 | "
          "App p50 / p95 | Queue p95 | Start-up p95 | Compile p95 | Total time |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    stats.sort(key=lambda s: s["label"])
    for s in stats:
        L.append(f"| `{s['label']}` | {s['viewer_runs']} / {s['app_runs']} | {s['viewers']} | {s['cache']} | {s['failed']} | "
                 f"{s['access']} | {fmt_s(s['v50'])} / {fmt_s(s['v95'])} | {fmt_s(s['a50'])} / {fmt_s(s['a95'])} | "
                 f"{fmt_s(s['q95'])} | {fmt_s(s['s95'])} | {fmt_s(s['c95'])} | {fmt_s(s['total_ms'])} |")
    L += ["", "### Scan (medians per run)", "",
          "Scan figures can be incomplete when a source table has a row filter or column mask that applies to the "
          "person or service principal running the query: those runs report only the small joined tables, while the "
          "same SQL run by someone the policy exempts reports the full scan. A maximum far above the median rows read "
          "is the sign. Durations are complete either way.", "",
          "| Dataset | Bytes read | Files read / pruned | Pruned (all runs) | Rows read | Rows read (max) | Rows out | "
          "Max spill | Total bytes |",
          "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for s in stats:
        L.append(f"| `{s['label']}` | {fmt_bytes(s['b50'])} | {fmt_n(s['files50'])} / {fmt_n(s['pruned50'])} | "
                 f"{fmt_pct(s['prune'])} | {fmt_n(s['rows50'])} | {fmt_n(s['rowsmax'])} | {fmt_n(s['out50'])} | "
                 f"{fmt_bytes(s['spill'])} | {fmt_bytes(s['bytes'])} |")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--env", default="prod", choices=sorted(APPS))
    ap.add_argument("--profile", required=True, help="Databricks CLI profile for that workspace")
    ap.add_argument("--warehouse", default=os.getenv("DATABRICKS_WAREHOUSE_ID") or None,
                    help="LakeDash's SQL warehouse, which also runs the history query (default: $DATABRICKS_WAREHOUSE_ID)")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--out", help="write the markdown here instead of printing it (usage/ is gitignored)")
    ap.add_argument("--app", help="app name (default: lakedash, lakedash-dev or lakedash-test, as in databricks.yml)")
    ap.add_argument("--app-sp", help="the app's service principal application id (default: looked up from the app)")
    ap.add_argument("--app-log", help="a saved app log; its dataset_query statement IDs are cross-checked")
    ap.add_argument("--all-clients", action="store_true",
                    help="also consider untagged SELECTs from named clients (slower; finds runs a tool relabelled)")
    a = ap.parse_args(argv)
    if not a.warehouse:
        ap.error("--warehouse is required (or set DATABRICKS_WAREHOUSE_ID)")
    if not 1 <= a.days <= 90:
        ap.error("--days must be 1..90")

    from databricks.sdk import WorkspaceClient

    from portal.registry import load_all

    w = WorkspaceClient(profile=a.profile)
    app_sp = a.app_sp or w.apps.get(a.app or APPS[a.env]).service_principal_client_id
    texts, runs = fetch(w, a.warehouse, a.days, app_sp, a.all_clients)
    boards = load_all(env=a.env)
    targets = targets_for(boards)
    attribution = attribute_runs(a.env, texts, runs, targets)
    md = render(a.env, a.warehouse, a.days, texts, runs, targets,
                log_ids=app_log_ids(a.app_log) if a.app_log else None, datasets=datasets_for(boards, a.env),
                attribution=attribution)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(md, encoding="utf-8")
        print(f"wrote {a.out}: {len(runs)} records, {attribution.attributed} dataset runs attributed")
    else:
        print(md)
    if attribution.masked:
        print(f"WARNING: {masked_warning(attribution)}", file=sys.stderr)
    if attribution.redacted and not attribution.attributed:
        print("ERROR: no dataset run could be attributed and statement text was masked; the report is empty because "
              "of access, not because nothing ran.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
