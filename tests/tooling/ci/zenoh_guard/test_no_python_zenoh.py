"""Self-tests for the shrink-only Python Zenoh import gate."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

import pytest

from scripts.ci import check_no_python_zenoh as gate
from .support import commit, git, write

ROOT = Path(gate.__file__).resolve().parents[2]


def found(body: str) -> Counter:
    return gate.scan_source("case.py", body)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("import zenoh\n", {("case.py", "import-zenoh", "zenoh"): 1}),
        ("import zenoh.config as config\n", {("case.py", "import-zenoh", "zenoh.config"): 1}),
        ("from zenoh import Config\n", {("case.py", "import-zenoh", "zenoh"): 1}),
        ("from zenoh.config import Config\n", {("case.py", "import-zenoh", "zenoh.config"): 1}),
        ("import importlib\nimportlib.import_module('zenoh')\n", {("case.py", "dynamic-zenoh", "zenoh"): 1}),
        ("import importlib as il\nil.import_module('zenoh.config')\n", {("case.py", "dynamic-zenoh", "zenoh.config"): 1}),
        ("from importlib import import_module as load\nload('zenoh')\n", {("case.py", "dynamic-zenoh", "zenoh"): 1}),
        ("__import__('zenoh')\n", {("case.py", "dynamic-zenoh", "zenoh"): 1}),
        ("from other import ZenohTransport\n", {("case.py", "legacy-name", "ZenohTransport"): 1}),
        ("from other import ZenohConfig\n", {("case.py", "legacy-name", "ZenohConfig"): 1}),
        ("import mobe.core.edge.adapters.transport.transport.zenoh.transport\n", {("case.py", "legacy-module", "mobe.core.edge.adapters.transport.transport.zenoh.transport"): 1}),
        ("from mobe.core.edge.adapters.transport.transport.zenoh import presence\n", {("case.py", "legacy-module", "mobe.core.edge.adapters.transport.transport.zenoh"): 1}),
        ("importlib.import_module('mobe.core.edge.adapters.transport.transport.zenoh.config')\n", {("case.py", "legacy-module", "mobe.core.edge.adapters.transport.transport.zenoh.config"): 1}),
    ],
)
def test_each_forbidden_import_form(body: str, expected: dict) -> None:
    assert found(body) == Counter(expected)


def test_legacy_module_and_name_are_separate_findings() -> None:
    body = "from mobe.core.edge.adapters.transport.transport.zenoh.config import ZenohConfig\n"
    assert found(body) == Counter({
        ("case.py", "legacy-module", "mobe.core.edge.adapters.transport.transport.zenoh.config"): 1,
        ("case.py", "legacy-name", "ZenohConfig"): 1,
    })


@pytest.mark.parametrize(
    "body",
    [
        "import zenohless\n",
        "from other import ZenohTransportConfig\n",
        "importlib.import_module(name)\n",
        "TEXT = 'import zenoh'\n",
        "from mobe.core.edge.adapters.transport.transport.zenohless import port\n",
    ],
)
def test_safe_or_nonliteral_imports_are_not_findings(body: str) -> None:
    assert found(body) == Counter()


def test_only_documented_directories_are_excluded(tmp_path: Path) -> None:
    write(tmp_path, "src/example.py", "import zenoh\n")
    write(tmp_path, "docs/notes/history.py", "import zenoh\n")
    write(tmp_path, "scripts/archived/old.py", "import zenoh\n")
    write(tmp_path, "scripts/verify/live.py", "import zenoh\n")
    assert {key[0] for key in gate.scan(tmp_path)} == {"src/example.py", "scripts/verify/live.py"}


def ledger(root: Path, rows: Counter) -> None:
    write(root, gate.LEDGER_PATH, gate.render(rows))


def test_unledgere_d_and_stale_rows_fail(tmp_path: Path) -> None:
    write(tmp_path, "src/example.py", "import zenoh\nimport zenoh\n")
    ledger(tmp_path, Counter({("src/example.py", "import-zenoh", "zenoh"): 1}))
    report = gate.check(tmp_path, tmp_path / gate.LEDGER_PATH)
    assert [row["kind"] for row in report["violations"]] == ["new-import"]
    write(tmp_path, "src/example.py", "import zenoh\n")
    ledger(tmp_path, Counter({("src/example.py", "import-zenoh", "zenoh"): 2}))
    report = gate.check(tmp_path, tmp_path / gate.LEDGER_PATH)
    assert [row["kind"] for row in report["violations"]] == ["stale-ledger-row"]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    return tmp_path


def test_first_enablement_requires_the_exact_scan(repo: Path) -> None:
    base = commit(repo)
    write(repo, "src/example.py", "import zenoh\n")
    ledger(repo, gate.scan(repo))
    assert gate.check(repo, repo / gate.LEDGER_PATH, base)["status"] == "PASS"
    ledger(repo, Counter())
    report = gate.check(repo, repo / gate.LEDGER_PATH, base)
    assert "first-ledger-mismatch" in [row["kind"] for row in report["violations"]]


def test_adding_a_violation_and_its_ledger_row_fails_against_the_base(repo: Path) -> None:
    write(repo, "src/example.py", "import zenoh\n")
    ledger(repo, gate.scan(repo))
    base = commit(repo)
    write(repo, "src/example.py", "import zenoh\nfrom zenoh import Config\n")
    ledger(repo, gate.scan(repo))
    report = gate.check(repo, repo / gate.LEDGER_PATH, base)
    assert [row["kind"] for row in report["violations"]] == ["ledger-growth"]
    assert report["violations"][0]["subject"] == "zenoh"


def test_a_base_older_than_the_ledger_is_compared_with_the_first_parent(repo: Path) -> None:
    write(repo, "src/keep.py", "import zenoh\n")
    old_base = commit(repo)
    git(repo, "checkout", "-q", "-b", "change")
    write(repo, "src/other.py", "import json\n")
    commit(repo)
    git(repo, "checkout", "-q", "-")
    ledger(repo, gate.scan(repo))
    commit(repo)
    git(repo, "merge", "-q", "--no-ff", "-m", "merge", "change")
    path = repo / gate.LEDGER_PATH
    assert gate.check(repo, path, old_base)["status"] == "PASS"

    write(repo, "src/other.py", "import zenoh\n")
    ledger(repo, gate.scan(repo))
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--amend", "--no-edit")
    kinds = [row["kind"] for row in gate.check(repo, path, old_base)["violations"]]
    assert kinds == ["ledger-growth"]
    assert gate.write_pruned(repo, path, old_base) == 1


@pytest.mark.parametrize("ref", ["HEAD", "origin/dev", "abc123", "0" * 39])
def test_base_ref_must_be_a_full_sha(repo: Path, ref: str) -> None:
    with pytest.raises(ValueError):
        gate.load_base_ledger(repo, ref)


def test_final_also_rejects_the_python_distribution(tmp_path: Path) -> None:
    ledger(tmp_path, Counter())
    write(tmp_path, "pyproject.toml", 'dependencies = ["eclipse-zenoh==1.9.0"]\n')
    write(tmp_path, "uv.lock", 'name = "eclipse-zenoh"\n')
    report = gate.check(tmp_path, tmp_path / gate.LEDGER_PATH, final=True)
    assert [row["kind"] for row in report["violations"]] == ["python-dependency", "lock-dependency"]
    write(tmp_path, "pyproject.toml", "dependencies = []\n")
    write(tmp_path, "uv.lock", "packages = []\n")
    assert gate.check(tmp_path, tmp_path / gate.LEDGER_PATH, final=True)["status"] == "PASS"


def test_committed_ledger_matches_the_repository_scan() -> None:
    allowed = gate.load_ledger(ROOT / gate.LEDGER_PATH)
    current = gate.scan(ROOT)
    assert +allowed == +current
    assert json.loads((ROOT / gate.LEDGER_PATH).read_text(encoding="utf-8"))["schema"] == 1
