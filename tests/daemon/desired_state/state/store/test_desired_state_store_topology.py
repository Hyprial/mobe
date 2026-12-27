"""Topological guards for the SQLite-only desired-state authority (U0a-2).

Two structural facts the design rests on, each pinned so that BREAKING it
turns a test red -- not "today it passes":

  1. One document per state directory.  Two stores aiming DIFFERENT
     documents at the same directory would silently clobber each other's
     committed state; the store refuses that construction loudly.

  2. Who constructs the stores.  The daemon's LifecycleCoordinator and
     the daemon's DesiredStateStore must receive the ONE shared
     ``StateDatabase`` instance (that is what makes in-process write
     contention impossible by construction).  The sanctioned constructions
     are:
       - application.py: LifecycleCoordinator(self.state_db, ...,
                         journal_store=self._state_persistence.settled_journal)
                         DesiredStateStore(..., state_db=self.state_db)
       - management.py:   DesiredStateStore(...) behind the
                          OfflineManagementLease / DaemonStateOwnershipFence
                          (flock-mutually-exclusive with a running daemon,
                          and that path never builds a process manager)
     The upgrade CLI separately counts the fleet through the read-only
     classmethod while the restarted daemon owns the document.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from mobe.core.runtime.agent.desired_state import (
    DesiredState,
    DesiredStateStore,
)

from mobe.kernel import DesiredStateError

_SRC = Path(__file__).resolve().parents[5] / 'src/mobe'


def test_two_stores_with_different_documents_in_one_dir_fail_loudly(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.json").write_text("[]", encoding="utf-8")
    (tmp_path / "b.json").write_text("[]", encoding="utf-8")
    live = DesiredStateStore(tmp_path / "a.json")

    with pytest.raises(DesiredStateError, match="one state directory"):
        DesiredStateStore(tmp_path / "b.json")
    assert live.load() is not None


def test_reopening_the_same_document_in_one_dir_is_fine(
    tmp_path: Path,
) -> None:
    first = DesiredStateStore(tmp_path / "desired-state.json")
    first.set_mailbox_role(True)
    second = DesiredStateStore(tmp_path / "desired-state.json")
    assert second.load() == DesiredState(as_mailbox=True)


def _construction_sites(call: str) -> list[tuple[Path, str]]:
    """Every ``call(...)`` occurrence in src, with its surrounding text."""

    origins = {
        "LifecycleCoordinator": {
            "core/app/application/actors/lifecycle_ops.py": "daemon/application.py",
        },
        "DesiredStateStore": {
            "core/app/application/__init__.py": "daemon/application.py",
            "core/app/operations/management.py": "daemon/management.py",
        },
    }.get(call, {})
    grouped: dict[Path, list[str]] = {}
    for path in sorted(_SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(path))
        constructions = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                         and isinstance(node.func, ast.Name) and node.func.id == call]
        if not constructions:
            continue
        if re.search(rf"(class {call}\b|def {call}\b)", text):
            raise AssertionError(
                f"scan assumption broken: {path} defines {call}; the scan "
                "only looks for construction call sites"
            )
        relative = str(path.relative_to(_SRC))
        if relative in origins and len(constructions) != len({call}):
            raise AssertionError(f"Additional constructor at the exact native site: {relative}")
        origin = _SRC / origins.get(relative, relative)
        grouped.setdefault(origin, []).append(text)
    return [(path, "\n".join(grouped[path])) for path in sorted(grouped)]


def _assert_shared_lifecycle_constructor(text: str) -> None:
    calls = [
        node
        for node in ast.walk(ast.parse(text))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "LifecycleCoordinator"
    ]
    assert len(calls) == 1, "expected exactly one LifecycleCoordinator call"
    call = calls[0]
    assert call.args and ast.unparse(call.args[0]) == "self.state_db", (
        "LifecycleCoordinator no longer receives the daemon's shared StateDatabase"
    )
    journal = next(
        (keyword.value for keyword in call.keywords if keyword.arg == "journal_store"),
        None,
    )
    assert journal is not None and ast.unparse(journal) == (
        "self._state_persistence.settled_journal"
    ), "LifecycleCoordinator no longer uses the StatePersistence journal owner"


def test_lifecycle_process_manager_has_exactly_one_construction_site() -> None:
    sites = _construction_sites("LifecycleCoordinator")
    assert [path.name for path, _text in sites] == ["application.py"], (
        "a second LifecycleCoordinator construction point appeared: the "
        "journal and the desired-state store share ONE StateDatabase only "
        "because the daemon wires the same instance through this single "
        "site; wire the new site through the same shared instance and "
        "update this test deliberately"
    )
    text = sites[0][1]
    _assert_shared_lifecycle_constructor(text)

    persistence = "\n".join((_SRC / "core/app/state_persistence" / name).read_text(encoding="utf-8")
                            for name in ("authority.py", "ports.py"))
    assert "self.state_db: StateDatabase = desired_store.state_db" in persistence
    assert "self._journal_store = _LifecycleStore(self.state_db)" in persistence
    assert "settlement_owner = _SettlementWaitingOwner(self)" in persistence
    assert "self.state_db = owner.state_db" in persistence
    assert "self.settled_journal = _JournalPort(settlement_owner)" in persistence
    assert "self._state_db = owner.state_db" in persistence


def test_lifecycle_topology_guard_rejects_split_db_or_journal() -> None:
    text = (_SRC / "core/app/application/actors/lifecycle_ops.py").read_text(encoding="utf-8")
    split_db = text.replace(
        "manager = LifecycleCoordinator(\n            self.state_db,",
        "manager = LifecycleCoordinator(\n            StateDatabase(self.state_dir / 'other.sqlite3'),",
        1,
    )
    assert split_db != text, "DB negative control no longer targets the constructor"
    with pytest.raises(AssertionError, match="shared StateDatabase"):
        _assert_shared_lifecycle_constructor(split_db)

    split_journal = text.replace(
        "journal_store=self._state_persistence.settled_journal,",
        "journal_store=None,",
        1,
    )
    assert split_journal != text, "journal negative control lost its target"
    with pytest.raises(AssertionError, match="StatePersistence journal owner"):
        _assert_shared_lifecycle_constructor(split_journal)


def test_desired_state_store_has_exactly_two_construction_sites() -> None:
    sites = _construction_sites("DesiredStateStore")
    assert [path.name for path, _text in sites] == [
        "application.py",
        "management.py",
    ], (
        "a DesiredStateStore construction point appeared or vanished in src: "
        "the daemon's store must receive the shared StateDatabase and the "
        "offline store must stay behind the ownership fence; update this "
        "test deliberately"
    )
    for path, text in sites:
        match = re.search(r"DesiredStateStore\(([^)]*)\)", text, re.DOTALL)
        assert match is not None
        if path.name == "application.py":
            assert "state_db=self.state_db" in match.group(1), (
                "the daemon's DesiredStateStore no longer shares the "
                "daemon's StateDatabase"
            )
        else:
            before = text[: match.start()]
            fence = before.rfind("DaemonStateOwnershipFence.acquire")
            assert fence != -1, (
                "the offline DesiredStateStore lost its ownership fence "
                "(it would no longer be mutually exclusive with a running "
                "daemon)"
            )


_FLEET_COUNT_RETURN = "return DesiredStateStore.count_connectors(services._state_dir())"


def _assert_cli_only_counts_desired_state(text: str) -> None:
    functions = [
        node
        for node in ast.parse(text).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == "_desired_connector_rows"
    ]
    assert len(functions) == 1, "upgrade must have one fleet-count function"
    function = functions[0]
    actual = function.body[1:] if ast.get_docstring(function) is not None else function.body
    expected = ast.parse(
        "services = get_services()\n"
        "from mobe.daemon import DesiredStateStore\n"
        f"{_FLEET_COUNT_RETURN}\n"
    ).body
    assert [ast.dump(node) for node in actual] == [ast.dump(node) for node in expected], (
        "CLI fleet count must only get services, import DesiredStateStore, "
        "and return the read-only count for its own state directory"
    )


def test_cli_fleet_count_uses_read_only_store_entry_point() -> None:
    cli = (_SRC / "cli/commands/upgrade/commands.py").read_text(encoding="utf-8")
    _assert_cli_only_counts_desired_state(cli)


@pytest.mark.parametrize(
    "replacement",
    [
        'document = services._state_dir() / "desired-state.json"\n'
        "    state = DesiredStateStore(document).load()\n"
        "    return len(state.harnesses) + len(state.adapters)",
        f"DesiredStateStore.save(None)\n    {_FLEET_COUNT_RETURN}",
        f"del DesiredStateStore.count_connectors\n    {_FLEET_COUNT_RETURN}",
        'return DesiredStateStore.count_connectors(Path("/other"))',
        "DesiredStateStore.count_connectors(services._state_dir())\n    return 0",
        f"record_count()\n    {_FLEET_COUNT_RETURN}",
    ],
    ids=["legacy-load", "write", "delete", "wrong-dir", "discarded-count", "extra-call"],
)
def test_cli_fleet_count_guard_rejects_other_operations(replacement: str) -> None:
    cli = (_SRC / "cli/commands/upgrade/commands.py").read_text(encoding="utf-8")
    mutant = cli.replace(_FLEET_COUNT_RETURN, replacement, 1)
    assert mutant != cli, "negative control no longer targets the fleet count"
    with pytest.raises(AssertionError, match="CLI fleet count must only"):
        _assert_cli_only_counts_desired_state(mutant)
