"""Self-test of the CRDT access gate."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import subprocess

import pytest

from scripts.ci import check_crdt_access as gate

HANDLER = "src/mobe/core/domain/handler.py"
WRITE = "def f(fs):\n    fs.write_text(s, n, c)\n"


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "--allow-empty", "-m", "c")
    return git(root, "rev-parse", "HEAD")


def ledger(root: Path, r2: int = 0, r3: int = 0) -> None:
    write(root, gate.BASELINE_RELATIVE_PATH, gate.render(+Counter({(HANDLER, "R2"): r2, (HANDLER, "R3"): r3})))


def kinds(report: dict) -> list[str]:
    return [violation["kind"] for violation in report["violations"]]


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(gate, "TEXT_WRITES", {})
    git(tmp_path, "init", "-q")
    write(tmp_path, HANDLER, "")
    ledger(tmp_path)
    return tmp_path


@pytest.mark.parametrize("name", sorted(gate.CONTROLS))
def test_control(name: str) -> None:
    source, expected = gate.CONTROLS[name]
    assert sorted(item.rule for item in gate.scan_source(source, HANDLER)) == expected


def test_a_failing_control_stops_the_run(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setitem(gate.CONTROLS, "broken", ("import json\n", ["R1"]))
    assert gate.main(["--root", str(repo)]) == 3
    assert "broken" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("body", "kind"),
    [("import pycrdt\n", "R1"), ("def f(fs):\n    return fs.write_text\n", "INDIRECT"), (WRITE, "R2"), (WRITE, "R3")],
)
def test_a_new_violation_fails(repo: Path, body: str, kind: str) -> None:
    write(repo, HANDLER, body)
    assert kind in kinds(gate.check(repo, None))
    assert gate.main(["--root", str(repo)]) == 1


def test_the_adapter_may_import_pycrdt(repo: Path) -> None:
    write(repo, f"{gate.ADAPTER}/document/model.py", "import pycrdt\n")
    write(repo, f"{gate.ADAPTER}_other/model.py", "import pycrdt\n")
    violations = gate.check(repo, None)["violations"]
    assert [item["path"] for item in violations] == [f"{gate.ADAPTER}_other/model.py"]


def test_ledger_rows_must_match_the_scan(repo: Path) -> None:
    write(repo, HANDLER, WRITE)
    ledger(repo, r2=1, r3=1)
    assert gate.check(repo, None)["status"] == "PASS"
    ledger(repo, r2=2, r3=1)
    assert kinds(gate.check(repo, None)) == ["stale-ledger-row"]


def test_a_ledger_row_cannot_be_added_against_the_base(repo: Path) -> None:
    base = commit(repo)
    write(repo, HANDLER, WRITE)
    ledger(repo, r2=1, r3=1)
    assert gate.check(repo, None)["status"] == "PASS"
    assert kinds(gate.check(repo, base)) == ["ledger-growth", "ledger-growth"]


def test_the_first_ledger_has_no_base(repo: Path) -> None:
    (repo / gate.BASELINE_RELATIVE_PATH).unlink()
    base = commit(repo)
    write(repo, HANDLER, WRITE)
    ledger(repo, r2=1, r3=1)
    assert gate.check(repo, base)["status"] == "PASS"
    ledger(repo, r2=2, r3=1)
    assert kinds(gate.check(repo, base)) == ["stale-ledger-row"]


def test_prune_shrinks_and_refuses_growth(repo: Path) -> None:
    write(repo, HANDLER, WRITE + WRITE)
    ledger(repo, r2=2, r3=2)
    base = commit(repo)
    write(repo, HANDLER, WRITE)
    assert gate.write_pruned(repo, base) == 0
    assert gate.check(repo, base)["ledger"] == {"R2": 1, "R3": 1}
    write(repo, HANDLER, WRITE * 3)
    assert gate.write_pruned(repo, base) == 1


VERSIONED = "def f(fs):\n    fs.write_text(s, n, c, expect_version=v)\n"
KINDED = "def f(fs):\n    fs.write_text(s, n, c, atomic_json=True)\n"


@pytest.mark.parametrize(
    ("before", "after", "moves", "violations"),
    [
        pytest.param({"a": WRITE}, {"b": WRITE}, 2, [], id="move"),
        pytest.param({"a": WRITE * 2}, {"b": WRITE, "c": WRITE}, 4, [], id="split"),
        pytest.param({"a": WRITE, "b": WRITE}, {"c": WRITE * 2}, 2, [], id="merge"),
        pytest.param({"a": WRITE * 2}, {"a": WRITE, "b": WRITE}, 2, [], id="part of a file"),
        pytest.param({"a": WRITE * 2}, {"b": WRITE}, 2, [], id="move and fix one"),
        pytest.param({"a": WRITE}, {"b": WRITE * 2}, 0, ["ledger-growth"] * 2, id="move and add one"),
        pytest.param({"a": WRITE}, {"a": WRITE, "b": WRITE}, 0, ["ledger-growth"] * 2, id="copy"),
        pytest.param({"a": KINDED}, {"b": VERSIONED}, 0, ["ledger-growth"], id="one rule does not pay for the other"),
    ],
)
def test_a_ledger_row_moves_between_files_without_net_growth(
    repo: Path, before: dict, after: dict, moves: int, violations: list[str],
) -> None:
    def state(files: dict) -> None:
        for name in "abc":
            write(repo, f"src/mobe/core/{name}.py", files.get(name, ""))

    state(before)
    counts, _ = gate.ledger_counts(gate.scan(repo))
    write(repo, gate.BASELINE_RELATIVE_PATH, gate.render(counts))
    base = commit(repo)
    state(after)
    assert gate.write_pruned(repo, base) == (1 if violations else 0)
    counts, _ = gate.ledger_counts(gate.scan(repo))
    write(repo, gate.BASELINE_RELATIVE_PATH, gate.render(counts))
    report = gate.check(repo, base)
    assert kinds(report) == violations
    assert len(report["moved"]) == moves


def test_a_moved_row_is_printed_and_passes(repo: Path, capsys) -> None:
    write(repo, HANDLER, WRITE)
    ledger(repo, r2=1, r3=1)
    base = commit(repo)
    write(repo, HANDLER, "")
    write(repo, "src/mobe/core/domain/moved.py", WRITE)
    assert gate.main(["--root", str(repo), "--base-ref", base, "--write-pruned-baseline"]) == 0
    assert gate.main(["--root", str(repo), "--base-ref", base]) == 0
    assert "::notice file=src/mobe/core/domain/moved.py" in capsys.readouterr().out


def test_a_text_exception_covers_its_count_and_function_only(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "TEXT_WRITES", {(HANDLER, "f"): 1})
    text = "def f(fs):\n    fs.write_text(s, n, c, expect_version=v)\n"
    write(repo, HANDLER, text)
    assert gate.check(repo, None)["status"] == "PASS"
    write(repo, HANDLER, text + "    fs.write_text(s, m, c, expect_version=v)\n")
    assert kinds(gate.check(repo, None)) == ["R2"]
    write(repo, HANDLER, text.replace("def f", "def g"))
    assert kinds(gate.check(repo, None)) == ["stale-text-exception", "R2"]


def test_loop_reads_are_reported_when_new_and_never_fail(repo: Path, capsys) -> None:
    read = "def {}(fs):\n    for n in names:\n        fs.read_text(s, n)\n"
    write(repo, HANDLER, read.format("old"))
    base = commit(repo)
    write(repo, HANDLER, "\n\n" + read.format("old") + read.format("new"))
    report = gate.check(repo, base)
    assert (report["status"], [item["line"] for item in report["reminders"]]) == ("PASS", [8])
    assert gate.main(["--root", str(repo), "--base-ref", base]) == 0
    assert "::warning file=" in capsys.readouterr().out


@pytest.mark.parametrize("ref", ["origin/dev", "HEAD", "abc123", "0" * 40])
def test_base_ref_must_be_an_available_full_sha(repo: Path, ref: str) -> None:
    assert gate.main(["--root", str(repo), "--base-ref", ref]) == 2


@pytest.mark.parametrize("row", [{"rule": "R1", "count": 1}, {"rule": "R4", "count": 1}, {"rule": "R2", "count": 0}])
def test_only_r2_and_r3_can_be_in_the_ledger(repo: Path, row: dict) -> None:
    write(repo, gate.BASELINE_RELATIVE_PATH, json.dumps({"schema": 1, "entries": [{"path": HANDLER, **row}]}))
    assert gate.main(["--root", str(repo)]) == 2


def test_an_empty_scan_root_is_an_error(tmp_path: Path) -> None:
    ledger(tmp_path)
    assert gate.main(["--root", str(tmp_path)]) == 2


def test_the_repository_passes() -> None:
    assert gate.check(gate.ROOT, None)["violations"] == []
