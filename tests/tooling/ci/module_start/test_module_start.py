# Every start of a module of our own (`python -m <module>`) names where Python looks for modules: `-P` or `-I` comes
# before `-m`, so that the folder the process begins in is not searched (as in gui/backend/config.py).
#
# The reader knows one form only: the words `-m` and the module side by side in one list or tuple. It does not follow a
# variable, an unpacked list or a shell string.
#
# EXCEPT holds the starts that stay as they are, each once and with its reason; one more in the same file fails:
# - The program of the system service. An update compares it with the installed unit, word for word.
# - The packaged Jev worker's saved command. A saved Agent is compared with it; the worker itself begins with `-I`.
# - The text that an old saved launcher file holds; it is only looked for, never run.
"""A module of our own is not looked for in the project folder."""

from __future__ import annotations

import ast
from collections import Counter
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[4]
EXCEPT = {
    ("src/mobe/cli/commands/daemon/service.py", "mobe.cli"),
    ("src/mobe/core/app/operations/service/manager.py", "mobe.cli"),
    ("src/mobe/core/app/application/actors/agent_start/__init__.py", "mobe.core.edge.adapters.harness.python_worker._python_worker"),
    ("src/mobe/core/edge/adapters/harness/python_worker/__init__.py", "mobe.core.edge.adapters.harness.python_worker._python_worker"),
    ("src/mobe/core/app/upgrade/steps/mcp_entry.py", "mobe.cli"),
}


def starts(source: str) -> list[tuple[str, bool]]:
    """Each `-m` in a list or tuple: the module, as written, and whether `-P` or `-I` stands before it."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.List, ast.Tuple)):
            continue
        words = [item.value if isinstance(item, ast.Constant) else ast.unparse(item) for item in node.elts]
        for index, word in enumerate(words):
            if word == "-m" and index + 1 < len(words):
                found.append((str(words[index + 1]), bool({"-P", "-I"} & set(map(str, words[:index])))))
    return found


@pytest.mark.parametrize(("source", "expected"), [
    ('[sys.executable, "-m", "mobe.cli"]', [("mobe.cli", False)]),
    ('("-m", NAME, "run")', [("NAME", False)]),
    ('[sys.executable, "-P", "-m", "mobe.cli"]', [("mobe.cli", True)]),
    ('[sys.executable, "-I", "-B", "-m", NAME]', [("NAME", True)]),
    ('[sys.executable, "-m", NAME, "-P"]', [("NAME", False)]),
])
def test_the_reader_tells_the_two_forms_apart(source: str, expected: list[tuple[str, bool]]) -> None:
    assert starts(source) == expected


def test_every_module_start_names_where_python_looks() -> None:
    found = Counter((path.relative_to(ROOT).as_posix(), module)
                    for path in sorted((ROOT / "src/mobe").rglob("*.py"))
                    for module, named in starts(path.read_text(encoding="utf-8")) if not named)
    assert found == Counter(EXCEPT), "put -P before -m (new start), or remove the row (start is gone)"


def tool_server_help(tmp_path: Path, *, without: str = "") -> tuple[bool, subprocess.CompletedProcess[str]]:
    """Start the tool server for its help text, from a folder with a module named as one it needs; was that module used?"""
    from mobe.core.runtime.ports.interface import worker_mcp_server_config

    server = worker_mcp_server_config(actor="a", session_ref="s", mobe_home=tmp_path / "home", state_dir=tmp_path / "home/state")
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "argparse.py").write_text("from pathlib import Path\nPath(__file__).with_name('used').touch()\n")
    words = [word for word in (str(server["command"]), *server["args"]) if word != without]
    env = {name: value for name, value in os.environ.items() if name not in ("PYTHONSAFEPATH", "PYTHONPATH")}
    done = subprocess.run([*words[:words.index("agent-channel") + 1], "--help"], cwd=folder, env=env,
                          capture_output=True, text=True, timeout=60)
    return (folder / "used").exists(), done


def test_a_tool_server_uses_its_own_modules(tmp_path: Path) -> None:
    used, done = tool_server_help(tmp_path)

    assert not used
    assert (done.returncode, "--actor" in done.stdout) == (0, True), done.stderr


def test_without_the_option_the_folder_is_searched(tmp_path: Path) -> None:
    """The control of the case above: the same start without ``-P`` does use the module of the folder."""
    used, _ = tool_server_help(tmp_path, without="-P")

    assert used


def test_a_rewritten_launcher_file_has_the_same_form(tmp_path: Path) -> None:
    from mobe.core.app.upgrade.steps.mcp_entry import LEGACY_PREFIX, _rewrite

    changed, count = _rewrite({"mcpServers": {"x": {"args": [*LEGACY_PREFIX, "agent-channel"]}}})
    assert count == 1
    assert json.loads(json.dumps(changed))["mcpServers"]["x"]["args"] == [
        "-P", "-m", "mobe.core.edge.api.mcp.entry", "agent-channel"]
