"""The app's dependencies are locked (decision 0027): src/requirements.in holds the ranges people edit, and
src/requirements.txt is the compiled lockfile Databricks Apps installs. These checks need no network."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
LOCK = (ROOT / "src/requirements.txt").read_text(encoding="utf-8")
PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def name_of(requirement: str) -> str:
    """The package name of one requirement line, the way pip compares names: lower case, - for _ and ."""
    return re.sub(r"[-_.]+", "-", re.split(r"[\[<>=!~;\s]", requirement.strip(), maxsplit=1)[0]).lower()


def requirements(text: str) -> list[str]:
    """Requirement lines only: no comments, no blank lines, no continuation lines (hashes)."""
    return [line for line in text.splitlines() if line and not line[0].isspace() and not line.startswith("#")]


def locked() -> dict[str, list[str]]:
    """Package name -> the hashes listed under its pin."""
    out, current = {}, None
    for line in LOCK.splitlines():
        if line and not line[0].isspace() and not line.startswith("#"):
            current = name_of(line)
            out[current] = []
        elif current and "--hash=sha256:" in line:
            out[current].append(line.strip())
    return out


def test_every_locked_package_is_an_exact_version_with_a_hash():
    lines = requirements(LOCK)
    assert lines, "src/requirements.txt has no requirements"
    assert [line for line in lines if not PIN.match(line)] == []
    assert [name for name, hashes in locked().items() if not hashes] == []


def test_everything_the_app_asks_for_is_in_the_lockfile():
    asked = {name_of(line.split("#")[0]) for line in requirements((ROOT / "src/requirements.in").read_text(encoding="utf-8"))}
    assert asked, "src/requirements.in has no requirements"
    assert sorted(asked - set(locked())) == []


def test_the_web_server_is_locked_and_not_left_to_the_runtime():
    # Databricks Apps pre-installs old versions of these; without a pin the app runs on those, not on what was tested.
    assert {"fastapi", "starlette", "uvicorn"} <= set(locked())


def test_the_dev_tools_are_exact_versions():
    lines = requirements((ROOT / "requirements-dev.txt").read_text(encoding="utf-8"))
    assert lines and [line for line in lines if not PIN.match(line)] == []


def test_nothing_is_installed_in_the_same_command_as_the_lockfile():
    # pip checks hashes for every requirement named in a command that includes the lockfile, so an extra package
    # without a hash fails the install.
    files = [*sorted((ROOT / ".github/workflows").glob("*.yml")), ROOT / "azure-pipelines.yml",
             ROOT / "pipelines/deploy-steps.yml", ROOT / "README.md", ROOT / "CONTRIBUTING.md"]
    mixed = [f"{f.relative_to(ROOT)}: {line.strip()}" for f in files for line in f.read_text(encoding="utf-8").splitlines()
             if re.search(r"pip install .*-r src/requirements\.txt\s+[^#\s]", line)]
    assert mixed == []


def test_the_audit_reads_the_lockfile_and_runs_weekly_and_on_dependency_changes():
    wf = yaml.safe_load((ROOT / ".github/workflows/audit.yml").read_text(encoding="utf-8"))
    on = wf[True] if True in wf else wf["on"]  # YAML reads a bare `on` as the boolean true
    assert on["schedule"] and "src/requirements.txt" in on["pull_request"]["paths"]
    runs = [s.get("run", "") for s in wf["jobs"]["audit"]["steps"]]
    assert any("pip-audit" in r and "src/requirements.txt" in r and "--require-hashes" in r for r in runs)
    assert wf["permissions"] == {"contents": "read"}
