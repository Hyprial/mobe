"""Executable contract for the org-cell / user-cell permission boundary gate.

The gate is ``scripts/ci/check_cell_permission_boundary.py``
(docs/design/cell-permission-boundary-2026-12-09.md section 4).  User-cell
source may neither call nor import the interfaces that write members, roles
or admission policy.  The baseline is zero: the live tree must scan clean, and
a new call or a new import in a scanned file must turn the gate red.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "ci" / "check_cell_permission_boundary.py"
SPEC = importlib.util.spec_from_file_location("check_cell_permission_boundary", SCRIPT)
GATE = importlib.util.module_from_spec(SPEC)
sys.modules.setdefault(SPEC.name, GATE)
SPEC.loader.exec_module(GATE)

USER_FILE = "src/mobe/core/domain/cells/kinds/user/interface.py"


def _run(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--root", str(root)],
        capture_output=True,
        text=True,
        check=False,
    )


def _tree(tmp_path: Path) -> Path:
    for scan_root in GATE.SCAN_ROOTS:
        directory = tmp_path / scan_root
        directory.mkdir(parents=True)
        (directory / "__init__.py").write_text('"""Clean."""\n', encoding="utf-8")
    return tmp_path


def test_live_tree_scans_clean_through_the_workflow_entry_point() -> None:
    result = subprocess.run(
        [sys.executable, "-B", "scripts/ci/check_cell_permission_boundary.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "findings=0" in result.stdout


def test_every_scan_root_exists_and_holds_python_files() -> None:
    for scan_root in GATE.SCAN_ROOTS:
        assert list((ROOT / scan_root).rglob("*.py")), scan_root


def test_gate_runs_in_the_gate_static_job() -> None:
    for name in ("gate", "nightly-full"):
        workflow = (ROOT / ".github" / "workflows" / f"{name}.yml").read_text(encoding="utf-8")
        assert "check_module_boundaries" in workflow


def test_module_gate_rejects_permission_writes(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / USER_FILE).write_text("def grant(fs):\n    fs.invite('space', 'bob')\n")
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/ci/check_module_boundaries.py"), "--root", str(root)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 1
    assert "CPB001" in result.stderr


@pytest.mark.parametrize(
    ("addition", "rule"),
    [
        ("\n\ndef grant(fs):\n    fs.invite('space', 'user:bob', 'rw')\n", "CPB001"),
        ("\n\ndef drop(fs):\n    fs.remove_member('space', 'user:bob')\n", "CPB001"),
        ("\nfrom mobe.core.domain.cells.kinds.org.network.service import OrgNetworkService\n", "CPB002"),
        ("\nimport mobe.core.domain.cells.kinds.org.org_directory.policy\n", "CPB002"),
        ("\n\ndef go(app):\n    app.request('org.invite', {})\n", "CPB003"),
    ],
    ids=["new-call", "new-remove-member", "new-import", "new-policy-import", "dispatch-by-name"],
)
def test_a_new_violation_in_a_real_user_cell_file_turns_the_gate_red(
    tmp_path: Path, addition: str, rule: str
) -> None:
    root = _tree(tmp_path)
    target = root / USER_FILE
    target.write_text((ROOT / USER_FILE).read_text(encoding="utf-8") + addition, encoding="utf-8")
    result = _run(root)
    assert result.returncode == 1
    assert f"{USER_FILE}:" in result.stdout
    assert rule in result.stdout


def test_the_unmodified_real_user_cell_file_is_clean(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    shutil.copyfile(ROOT / USER_FILE, root / USER_FILE)
    result = _run(root)
    assert result.returncode == 0, result.stdout + result.stderr


def test_relative_import_of_the_org_network_resolves_and_fails() -> None:
    source = "from ...org.network import service\n"
    findings = GATE.scan_source(source, "src/mobe/core/domain/cells/kinds/user/impl/x.py")
    assert [finding.detail for finding in findings] == [
        "imports mobe.core.domain.cells.kinds.org.network.service"
    ]


def test_comments_docstrings_and_string_data_are_not_findings() -> None:
    assert GATE.scan_source(GATE.CLEAN_CONTROL, USER_FILE) == []


def test_a_missing_scan_root_fails_instead_of_passing(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    shutil.rmtree(root / GATE.SCAN_ROOTS[-1])
    result = _run(root)
    assert result.returncode == 1
    assert "is missing or holds no Python files" in result.stderr


def test_built_in_negative_controls_fail_when_the_rules_stop_matching(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert GATE.run_negative_controls() == []
    monkeypatch.setattr(GATE, "FORBIDDEN_ATTRIBUTES", frozenset())
    monkeypatch.setattr(GATE, "FORBIDDEN_MODULES", ())
    failures = GATE.run_negative_controls()
    assert "negative control 'new-call' was not reported" in failures
    assert "negative control 'new-import' was not reported" in failures
