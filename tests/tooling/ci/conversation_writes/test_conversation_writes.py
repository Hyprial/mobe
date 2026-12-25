"""Self-test of the conversation write gate."""

from __future__ import annotations

import ast
from collections import Counter
import json
from pathlib import Path
import subprocess

import pytest

from scripts.ci import check_conversation_writes as gate

CHECKER = "scripts/ci/check_conversation_writes.py"
SENDER = f"{gate.MESSAGING}/sender.py"
OTHER = f"{gate.MESSAGING}/other.py"
OLD = f"{gate.OLD_PACKAGE}/peer.py"
PICK = "def f(app):\n    return peer.recipient_pin(app, 'u')\n"
VIOLATIONS = {
    "BODY": (SENDER, "def f(fs):\n    fs.write_text(s, block_path(c), body)\n"),
    "SEND": (SENDER, PICK),
    "ENTRY": (OLD, "def send_again(app):\n    pass\n"),
    "READ": (SENDER, "def f(fs, c):\n    return fs.read_text(s, block_path(c))\n"),
    "QUEUE": (SENDER, "def f(self, a):\n    return self._inbox.pending_messages(a)\n"),
    "IMPORT": (SENDER, f"from {gate.IN}.groups import GroupLog\n"),
    "OPEN": (SENDER, f"from {gate.IN}.interface import open_conversations\n"),
    "SURFACE": (f"{gate.CONVERSATIONS}/api.py", "class Conversations:\n    def raw(self):\n        pass\n"),
    "SQL": (SENDER, "S = 'SELECT payload FROM inbox'\n"),
    "CHANNEL": (SENDER, "def f(keys, p):\n    return keys.dm_seal(p)\n"),
}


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


def accept(root: Path) -> None:
    write(root, gate.BASELINE_RELATIVE_PATH, gate.render(gate.ledger_counts(gate.scan(root))))


def kinds(report: dict) -> list[str]:
    return [violation["kind"] for violation in report["violations"]]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    write(tmp_path, SENDER, "")
    write(tmp_path, OLD, "")
    write(tmp_path, CHECKER, f"LEDGER_RULES = {gate.LEDGER_RULES!r}\n")
    accept(tmp_path)
    return tmp_path


@pytest.mark.parametrize("name", sorted(gate.CONTROLS))
def test_control(name: str) -> None:
    path, source, expected = gate.CONTROLS[name]
    assert sorted(item.rule for item in gate.scan_source(source, path, gate.CONTROL_SURFACE)) == expected


def test_a_failing_control_stops_the_run(repo: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.setitem(gate.CONTROLS, "broken", (SENDER, "import json\n", ["SEND"]))
    assert gate.main(["--root", str(repo)]) == 3
    assert "broken" in capsys.readouterr().err


@pytest.mark.parametrize("rule", sorted(VIOLATIONS))
def test_a_new_violation_fails_and_says_what_to_do(repo: Path, rule: str, capsys) -> None:
    path, source = VIOLATIONS[rule]
    write(repo, path, source)
    assert gate.main(["--root", str(repo)]) == 1
    (violation,) = json.loads(capsys.readouterr().out)["violations"]
    assert (violation["kind"], violation["rule"], violation["path"]) == ("new", rule, path)
    assert gate.ADVICE[rule] in violation["fix"] and gate.DESIGN in violation["fix"] and (rule in gate.HARD_RULES or gate.EXCEPTION in violation["fix"])


@pytest.mark.parametrize("rule", gate.HARD_RULES)
def test_a_hard_rule_cannot_be_put_in_the_ledger(repo: Path, rule: str) -> None:
    write(repo, *VIOLATIONS[rule])
    accept(repo)
    assert kinds(gate.check(repo, None)) == ["new"]


def test_every_ledger_rule_has_a_violation_and_advice() -> None:
    assert set(VIOLATIONS) == {*gate.LEDGER_RULES, *gate.HARD_RULES}
    assert set(gate.ADVICE) == {*VIOLATIONS, "COPY"}


def test_the_ledger_cannot_accept_a_new_use(repo: Path) -> None:
    base = commit(repo)
    write(repo, SENDER, PICK)
    accept(repo)
    assert kinds(gate.check(repo, None)) == []
    assert kinds(gate.check(repo, base)) == ["ledger-growth"]
    assert gate.write_pruned(repo, base) == 1


def test_a_new_ledger_rule_can_list_its_first_rows(repo: Path, capsys) -> None:
    old_rules = tuple(rule for rule in gate.LEDGER_RULES if rule != "READ")
    write(repo, CHECKER, f"LEDGER_RULES = {old_rules!r}\nraise RuntimeError('do not execute the base checker')\n")
    base = commit(repo)
    write(repo, *VIOLATIONS["READ"])
    assert gate.write_pruned(repo, base) == 0
    assert gate.main(["--root", str(repo), "--base-ref", base]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["firstListed"] == ["READ"]
    assert report["ledger"]["READ"] == 1


def test_an_established_rule_cannot_grow_from_zero_rows(repo: Path) -> None:
    base = commit(repo)
    write(repo, *VIOLATIONS["READ"])
    accept(repo)
    report = gate.check(repo, base)
    assert report["firstListed"] == []
    assert [(row["kind"], row["rule"], row["base"]) for row in report["violations"]] == [("ledger-growth", "READ", 0)]
    assert gate.write_pruned(repo, base) == 1


@pytest.mark.parametrize("base_checker", [
    None,
    "OTHER = ()\n",
    "LEDGER_RULES = ['READ']\n",
    "LEDGER_RULES = ('READ', 1)\n",
    "LEDGER_RULES = ('READ',) + ()\n",
    "LEDGER_RULES = ('BODY',)\nLEDGER_RULES = ('READ',)\n",
    "LEDGER_RULES = (\n",
])
def test_a_base_ledger_requires_a_literal_rule_declaration(repo: Path, base_checker: str | None, capsys) -> None:
    if base_checker is None:
        (repo / CHECKER).unlink()
    else:
        write(repo, CHECKER, base_checker)
    base = commit(repo)
    with pytest.raises(ValueError, match=CHECKER):
        gate.check(repo, base)
    args = ["--root", str(repo), "--base-ref", base]
    assert gate.main(args) == 2
    assert CHECKER in json.loads(capsys.readouterr().err)["error"]
    assert gate.main([*args, "--write-pruned-baseline"]) == 2
    assert CHECKER in json.loads(capsys.readouterr().err)["error"]


def test_one_more_use_in_a_listed_function_fails(repo: Path) -> None:
    write(repo, SENDER, PICK)
    accept(repo)
    write(repo, SENDER, PICK + "    peer.recipient_pin(app, 'v')\n")
    assert kinds(gate.check(repo, None)) == ["new"]


def test_moved_code_passes_and_is_reported(repo: Path) -> None:
    write(repo, SENDER, PICK)
    accept(repo)
    base = commit(repo)
    write(repo, SENDER, "")
    write(repo, OTHER, PICK)
    accept(repo)
    report = gate.check(repo, base)
    assert kinds(report) == []
    assert [row["path"] for row in report["moved"]] == [OTHER]


def test_a_removed_use_must_leave_the_ledger(repo: Path) -> None:
    write(repo, SENDER, PICK)
    accept(repo)
    base = commit(repo)
    write(repo, SENDER, "")
    assert kinds(gate.check(repo, base)) == ["stale-ledger-row"]
    assert gate.write_pruned(repo, base) == 0
    assert kinds(gate.check(repo, base)) == []


def test_a_new_file_in_the_old_package_is_old(repo: Path) -> None:
    write(repo, f"{gate.OLD_PACKAGE}/retry.py", "def push(app):\n    pass\n")
    write(repo, f"{gate.CHANNEL_HOME}/log.py", "def append(app):\n    return peer.routes_for(app)\n")
    assert [item["path"] for item in gate.check(repo, None)["violations"]] == [f"{gate.OLD_PACKAGE}/retry.py"]


def test_the_allowed_names_come_from_the_interface(repo: Path) -> None:
    write(repo, SENDER, f"from {gate.IN}.interface import Message\n")
    assert kinds(gate.check(repo, None)) == ["new"]
    write(repo, f"{gate.INTERFACE}/__init__.py", '__all__ = ["Message"]\n')
    assert kinds(gate.check(repo, None)) == []
    write(repo, f"{gate.INTERFACE}/__init__.py", "from .api import Message\n")
    assert gate.main(["--root", str(repo)]) == 2


def test_a_name_the_facade_passes_on_is_found(repo: Path) -> None:
    write(repo, f"{gate.FACADE}.py", "from .alarm import Alarm\nfrom .conversations.groups import GroupLog\n")
    accept(repo)
    write(repo, SENDER, "from mobe.core.domain.messaging.interface import Alarm, GroupLog\n")
    violations = gate.check(repo, None)["violations"]
    assert [(item["path"], item["count"]) for item in violations] == [(SENDER, 1)]


def test_a_new_copy_only_reminds(repo: Path, capsys) -> None:
    table = "S = 'CREATE TABLE {} (id TEXT PRIMARY KEY, body TEXT NOT NULL)'\n"
    write(repo, SENDER, table.format("known"))
    base = commit(repo)
    write(repo, SENDER, table.format("known") + table.format("later"))
    assert gate.main(["--root", str(repo), "--base-ref", base]) == 0
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("::warning")]
    assert len(warnings) == 1 and "later" in warnings[0]


@pytest.mark.parametrize("ref", ["HEAD", "0" * 40])
def test_a_bad_base_is_not_a_pass(repo: Path, ref: str) -> None:
    commit(repo)
    assert gate.main(["--root", str(repo), "--base-ref", ref]) == 2


def test_a_bad_ledger_is_not_a_pass(repo: Path) -> None:
    write(repo, gate.BASELINE_RELATIVE_PATH, '{"schema": 1, "entries": [{"path": "a", "function": "f", "rule": "COPY", "count": 1}]}')
    assert gate.main(["--root", str(repo)]) == 2


@pytest.mark.parametrize("schema", ["true", "1.0", "2", "null"])
def test_a_wrong_schema_is_not_a_pass(repo: Path, schema: str) -> None:
    good = (repo / gate.BASELINE_RELATIVE_PATH).read_text(encoding="utf-8")
    bad = f'{{"schema": {schema}, "entries": []}}'
    write(repo, gate.BASELINE_RELATIVE_PATH, bad)
    assert gate.main(["--root", str(repo)]) == 2
    base = commit(repo)
    write(repo, gate.BASELINE_RELATIVE_PATH, good)
    assert gate.main(["--root", str(repo)]) == 0
    assert gate.main(["--root", str(repo), "--base-ref", base]) == 2


def test_the_named_modules_exist() -> None:
    paths = {*gate.KEPT_MODULES, *gate.OLD_MODULES, *(f"{name}.py" for name in gate.OLD_IMPORTS), gate.DESIGN}
    assert [path for path in sorted(paths) if not (gate.ROOT / path).is_file()] == []
    assert (gate.ROOT / gate.CONVERSATIONS).is_dir()


def test_every_old_name_is_still_defined() -> None:
    text = "\n".join((gate.ROOT / row).read_text(encoding="utf-8")
                     for row in {path for path, _function, _rule in ledger_rows()})
    names = gate.OLD_NAMES | gate.CHANNEL_NAMES | gate.CHANNEL_METHODS
    assert [name for name in sorted(names) if name not in text] == []
    peer = (gate.ROOT / f"{gate.PEER}.py").read_text(encoding="utf-8")
    assert [name for name in sorted(gate.PEER_NAMES) if f"def {name}(" not in peer] == []


def test_every_notice_is_still_sent() -> None:
    calls = [node for path in (gate.ROOT / gate.MESSAGING).rglob("*.py")
             for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
             if isinstance(node, ast.Call) and gate._last_name(node.func) == gate.USER_REQUEST]
    ids = [ast.unparse(keyword.value) for call in calls for keyword in call.keywords
           if keyword.arg == "conversation_id" and gate._is_notice(keyword.value)]
    assert [notice for notice in gate.NOTICES if not any(notice in item for item in ids)] == []


def ledger_rows() -> Counter:
    return gate._ledger(json.loads((gate.ROOT / gate.BASELINE_RELATIVE_PATH).read_text(encoding="utf-8")))
