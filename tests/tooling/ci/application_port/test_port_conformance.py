"""Executable contract for the pyright port-conformance gate (#1357, #1414).

A fake pyright (same CLI, same JSON shape) keeps these tests offline: it
rejects every canary and every ``reject_`` fixture line, as the real one does,
and each test removes or adds one diagnostic.  The real pyright runs in the
gate itself, where the canaries and the selftest are part of every verdict.
"""

from __future__ import annotations

import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
SCRIPT = ROOT / "scripts" / "ci" / "check_port_conformance.py"
SPEC = importlib.util.spec_from_file_location("check_port_conformance", SCRIPT)
assert SPEC and SPEC.loader
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)

PORTS = '''from typing import Protocol
class AlphaPort(Protocol):
    @property
    def ready(self) -> bool: ...
    def run(self, params) -> int: ...
class BetaPort(Protocol):
    owner: str
class AlphaBetaPort(AlphaPort, BetaPort, Protocol):
    """Combined."""
'''
WIRING = '''from typing import TYPE_CHECKING, cast
OLD = 1
if TYPE_CHECKING:
    from pkg.app import DaemonApplication
    from pkg.ports import AlphaPort, BetaPort
    _check_alpha_port: AlphaPort = cast("DaemonApplication", None)
    _check_beta_port: BetaPort = cast("DaemonApplication", None)
'''
FAKE = '''import json, pathlib, sys
extra = json.loads(pathlib.Path(__file__).with_name("extra.json").read_text())
files = [pathlib.Path(a) for a in sys.argv[1:] if a.endswith(".py")]
rows = []
def add(path, line, rule, message):
    rows.append({"file": str(path), "severity": "error", "rule": rule, "message": message,
                 "range": {"start": {"line": line - 1}}})
for path in files:
    for number, text in enumerate(path.read_text().splitlines(), 1):
        if text.startswith(("canary_", "reject_")) and extra.get("silent", "<none>") not in text:
            add(path, number, "reportAssignmentType", "not assignable")
        if extra.get("reject", "<none>") in text:
            add(path, number, "reportAssignmentType", "signature mismatch")
for line, rule, message in extra.get("wiring", []):
    add(files[0], line, rule, message)
print(json.dumps({"summary": {"filesAnalyzed": extra.get("analyzed", len(files))}, "generalDiagnostics": rows}))
sys.exit(extra.get("exit", 1))
'''
OLD_ROW = [2, "reportCallIssue", "old problem\n  detail"]
OLD_ENTRY = {"path": GATE.CHECKS, "rule": "reportCallIssue", "message": "old problem", "count": 1}


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for relative, text in ((f"{GATE.PORTS}/group/ports.py", PORTS), (GATE.CHECKS, WIRING)):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text(text, encoding="utf-8")
    (root / GATE.BASELINE_RELATIVE_PATH).parent.mkdir(parents=True)
    _ledger(root, [OLD_ENTRY])
    return root


def _ledger(root: Path, entries: list[dict]) -> None:
    text = json.dumps({"schema_version": 1, "entries": entries})
    (root / GATE.BASELINE_RELATIVE_PATH).write_text(text, encoding="utf-8")


def _run(root: Path, capsys: pytest.CaptureFixture[str], *args: str, **extra: object) -> tuple[int, dict]:
    fake = root.parent / "fake_pyright.py"
    fake.write_text(FAKE, encoding="utf-8")
    fake.with_name("extra.json").write_text(json.dumps({"wiring": [OLD_ROW], **extra}), encoding="utf-8")
    command = f"{shlex.quote(sys.executable)} {shlex.quote(str(fake))}"
    code = GATE.main(["--root", str(root), "--pyright", command, *args])
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


def _commit(root: Path) -> str:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false")
        return subprocess.run(["git", "-C", str(root), *identity, *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "base")
    return git("rev-parse", "HEAD")


def test_matching_ports_pass_with_one_canary_per_member(tree: Path, capsys) -> None:
    code, report = _run(tree, capsys)
    assert (code, report["status"], report["canaries"], report["violations"]) == (0, "PASS", 3, [])


def test_a_signature_mismatch_fails_and_cannot_be_ledgered(tree: Path, capsys) -> None:
    base = _commit(tree)
    code, report = _run(tree, capsys, reject="_check_alpha_port")
    assert code == 1
    assert report["violations"] == ["DaemonApplication does not match AlphaPort: signature mismatch"]
    code, _ = _run(tree, capsys, "--base-ref", base, "--write-pruned-baseline", reject="_check_alpha_port")
    assert code == 1
    assert json.loads((tree / GATE.BASELINE_RELATIVE_PATH).read_text())["entries"] == [OLD_ENTRY]


def test_a_port_without_a_check_fails_but_a_combined_port_needs_none(tree: Path, capsys) -> None:
    wiring = tree / GATE.CHECKS
    wiring.write_text("\n".join(line for line in WIRING.splitlines() if "_check_beta" not in line), encoding="utf-8")
    code, report = _run(tree, capsys)
    assert code == 1
    assert report["violations"] == [f"BetaPort has no _check_* line in {GATE.CHECKS}"]


def test_a_check_that_casts_to_something_else_fails(tree: Path, capsys) -> None:
    text = WIRING.replace('_check_beta_port: BetaPort = cast("DaemonApplication", None)',
                          '_check_beta_port: BetaPort = cast("Any", None)')
    (tree / GATE.CHECKS).write_text(text, encoding="utf-8")
    code, report = _run(tree, capsys)
    assert code == 1
    assert any("malformed conformance check" in row for row in report["violations"])


@pytest.mark.parametrize(
    ("extra", "error"),
    [
        ({"silent": "canary_AlphaPort_run"}, "does not compare these members"),
        ({"silent": "reject_wrong_return"}, "selftest mismatch"),
        ({"reject": "accept_same"}, "selftest mismatch"),
        ({"exit": 3}, "pyright exited 3"),
        ({"analyzed": 1}, "pyright analyzed 1 of 3 files"),
    ],
)
def test_a_run_without_its_controls_is_an_error(tree: Path, capsys, extra: dict, error: str) -> None:
    code, report = _run(tree, capsys, **extra)
    assert (code, report["status"]) == (2, "ERROR")
    assert error in report["error"]


def test_a_missing_pyright_is_an_error(tree: Path, capsys) -> None:
    assert GATE.main(["--root", str(tree), "--pyright", "/nonexistent/pyright"]) == 2
    assert "cannot run pyright" in json.loads(capsys.readouterr().err)["error"]


def test_the_ledger_only_shrinks(tree: Path, capsys) -> None:
    base = _commit(tree)
    new = [2, "reportCallIssue", "new problem"]
    code, report = _run(tree, capsys, "--base-ref", base, wiring=[OLD_ROW, new])
    assert code == 1 and "new diagnostic above the ledger" in report["violations"][0]
    _ledger(tree, [OLD_ENTRY, {**OLD_ENTRY, "message": "new problem"}])
    code, report = _run(tree, capsys, "--base-ref", base, wiring=[OLD_ROW, new])
    assert code == 1 and "grew against the base" in report["violations"][0]
    _ledger(tree, [OLD_ENTRY])
    code, report = _run(tree, capsys, "--base-ref", base, wiring=[])
    assert code == 1 and "stale ledger row" in report["violations"][0]
    assert _run(tree, capsys, "--base-ref", base, "--write-pruned-baseline", wiring=[])[0] == 0
    assert _run(tree, capsys, "--base-ref", base, wiring=[])[0] == 0


def test_an_unavailable_base_is_an_error_and_a_base_without_a_ledger_seeds_it(tree: Path, capsys) -> None:
    (tree / GATE.BASELINE_RELATIVE_PATH).unlink()
    base = _commit(tree)
    assert _run(tree, capsys, "--base-ref", base, "--write-pruned-baseline")[0] == 0
    assert _run(tree, capsys, "--base-ref", base)[0] == 0
    code, report = _run(tree, capsys, "--base-ref", "0" * 40)
    assert code == 2 and "is not available" in report["error"]


def test_the_repository_ports_all_have_a_check_and_ci_runs_the_gate() -> None:
    checks, _, malformed = GATE.conformance_checks(ROOT)
    assert checks.keys() == GATE.port_members(ROOT).keys() and not malformed
    assert GATE.DEFAULT_PYRIGHT.startswith("uvx --from pyright==")
    for workflow in ("gate.yml", "nightly-full.yml"):
        assert "check_port_conformance.py" in (ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8")
