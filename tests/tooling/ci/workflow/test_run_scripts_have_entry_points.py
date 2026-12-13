"""Every Python file a workflow runs must do something when it is run.

Decision record (KP-256 step 2, first real run 2026-12-07): the first real
``internal-publish`` run was green, its publish step ended after 0.2 s with no
output, and wheel-release was never dispatched. ``internal-publish.yml`` runs
``scripts/ci/internal_publish.py`` as a file; the file defined ``main`` and
never called it, so it exited 0. Its tests imported the module and called
``main()`` themselves. Nothing compared what the workflow runs with what the
file does when it is run, so the shape was green everywhere except in production.

This file is that comparison, for every workflow at once:

* every ``run:`` text of every workflow is read, line by line, with backslash
  continuations joined and the words of a ``for … in …; do`` loop of the same
  block expanded, so a script named through a loop variable is found too;
* a word that names a Python interpreter (``python``, ``python3``,
  ``python3.12``, ``py``, ``python.exe`` under any directory) followed by a
  ``.py`` file is a script the workflow runs. ``-c`` and ``-m`` start no file,
  and a ``.py`` path that is an argument of another command (``git diff … x.py``,
  a ``git ls-files`` pattern) is not one: only the word after the interpreter
  and its options counts;
* the entry point is judged with ``ast``: an ``if`` at module level whose
  condition compares ``__name__`` with ``"__main__"``, in either order. A text
  search would pass on the string inside a docstring or a nested function.

The set itself is asserted: it must name scripts this repository is known to
run, so a reader that stops finding anything cannot pass by finding nothing.
That is the same failure in a second place, and the mutation controls below
pin it.
"""
from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = ROOT / ".github" / "workflows"
PYTHON = re.compile(r"^(?:python[\d.]*|pypy[\d.]*|py|pythonw)(?:\.exe)?$", re.IGNORECASE)
LOOP = re.compile(r"^\s*for\s+([A-Za-z_][A-Za-z0-9_]*)\s+in\s+(.*?)\s*;?\s*do\s*$")
VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
KNOWN = ("scripts/ci/internal_publish.py", "scripts/ci/internal_track.py")


def run_blocks(node: object) -> Iterator[str]:
    """Every ``run:`` text of a parsed workflow document, wherever a step hides."""

    if isinstance(node, dict):
        run = node.get("run")
        if isinstance(run, str):
            yield run
        for value in node.values():
            yield from run_blocks(value)
    elif isinstance(node, list):
        for value in node:
            yield from run_blocks(value)


def logical_lines(run: str) -> Iterator[str]:
    """Lines with backslash continuations joined and comment lines dropped."""

    pending = ""
    for raw in run.splitlines():
        stripped = raw.strip()
        if not pending and (not stripped or stripped.startswith("#")):
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        yield pending + stripped
        pending = ""


def words_of(segment: str) -> list[str]:
    return [word.strip("\"'") for word in re.findall(r"""[^\s|;&<>]+|"[^"]*"|'[^']*'""", segment)]


def loop_values(run: str) -> dict[str, list[str]]:
    """Words a ``for name in w1 w2 …; do`` loop of this block takes, name -> words."""

    values: dict[str, list[str]] = {}
    for line in logical_lines(run):
        match = LOOP.match(line)
        if match:
            values.setdefault(match.group(1), []).extend(words_of(match.group(2)))
    return values


def script_of(command: str, loops: dict[str, list[str]]) -> list[str]:
    """The ``.py`` files ``command`` runs with a Python interpreter, loop variables expanded."""

    words = words_of(command)
    for index, word in enumerate(words):
        if not PYTHON.match(word.replace("\\", "/").rsplit("/", 1)[-1]):
            continue
        rest = words[index + 1:]
        while rest and rest[0].startswith("-"):
            if rest[0] in ("-c", "-m"):
                return []
            rest = rest[1:]
        if not rest or not rest[0].endswith(".py"):
            return []
        target = rest[0]
        found = []
        for name in VARIABLE.findall(target):
            for value in loops.get(name, []):
                found.append(target.replace("${" + name + "}", value))
        return sorted(set(found)) or [target]
    return []


def scripts_of(run: str) -> list[str]:
    found = []
    loops = loop_values(run)
    for line in logical_lines(run):
        for segment in re.split(r"\|\||&&|[;|&()\n]", line):
            found.extend(script_of(segment, loops))
    return sorted(set(found))


def run_scripts() -> dict[str, list[str]]:
    """Every Python file a workflow runs, path -> the workflows that run it."""

    found: dict[str, set[str]] = {}
    for path in sorted(WORKFLOWS.glob("*.y*ml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for run in run_blocks(document):
            for script in scripts_of(run):
                found.setdefault(script, set()).add(path.name)
    return {script: sorted(names) for script, names in sorted(found.items())}


def has_entry_point(path: Path) -> bool:
    """Whether the file has, at module level, ``if __name__ == "__main__":`` in either order."""

    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
            continue
        sides = [node.test.left, *node.test.comparators]
        if len(sides) != 2 or not isinstance(node.test.ops[0], (ast.Eq, ast.Is)):
            continue
        for name, literal in (sides, sides[::-1]):
            if isinstance(name, ast.Name) and name.id == "__name__" and isinstance(literal, ast.Constant) \
                    and literal.value == "__main__":
                return True
    return False


def offenders() -> list[str]:
    reported = []
    for script, names in run_scripts().items():
        path = ROOT / script
        if not path.is_file():
            reported.append(f"{script}: run by {', '.join(names)} but not in the repository")
        elif not has_entry_point(path):
            reported.append(f"{script}: run by {', '.join(names)} but has no `if __name__ == \"__main__\":` at module level")
    return reported


def test_every_python_file_a_workflow_runs_has_an_entry_point() -> None:
    reported = offenders()
    assert reported == [], (
        "a workflow runs these files as scripts, and a file without an entry point defines its "
        "functions and exits 0: a green step that did nothing (KP-256 step 2):\n" + "\n".join(reported)
    )


def test_the_reader_finds_scripts_this_repository_is_known_to_run() -> None:
    scripts = run_scripts()
    assert scripts, "the reader found no script in any workflow: it stopped reading, which must not read as clean"
    for known in KNOWN:
        assert known in scripts, f"{known} is run by a workflow and was not found"
    assert scripts["scripts/ci/internal_publish.py"] == ["internal-publish.yml"]
    assert "gate.yml" in scripts["scripts/ci/check_windows_portability.py"], "a script named through a loop variable"


def test_the_reader_sees_every_form_of_the_interpreter_and_joins_continuations() -> None:
    run = "\n".join([
        "uv run --no-project --python 3.12 python scripts/ci/one.py",
        "uv run --no-project --python \"${PYTHON_VERSION}\" python \\",
        "  scripts/ci/two.py --base-ref abc \\",
        "  --head HEAD",
        "uv run --locked --no-sync python -I scripts/ci/three.py",
        "python3 scripts/verify/four.py",
        ".venv\\Scripts\\python.exe scripts/ci/windows/five.py --tier 1",
        ".venv/bin/python scripts/ci/six.py",
        "for gate in alpha beta \\",
        "    gamma; do",
        "  uv run python \"scripts/ci/${gate}.py\"",
        "done",
    ])
    assert scripts_of(run) == sorted([
        "scripts/ci/one.py", "scripts/ci/two.py", "scripts/ci/three.py", "scripts/verify/four.py",
        "scripts/ci/windows/five.py", "scripts/ci/six.py",
        "scripts/ci/alpha.py", "scripts/ci/beta.py", "scripts/ci/gamma.py",
    ])


def test_the_reader_ignores_what_no_interpreter_runs() -> None:
    run = "\n".join([
        "uv run --no-project --python 3.12 python -c 'import os, sys; sys.path.insert(0,\"scripts/ci\")'",
        "uv run --locked --no-sync python -m compileall -q src tests contract",
        "git diff --exit-code \"$GITHUB_SHA\" -- install.sh scripts/ci/r2_upload.py",
        "git ls-files -z -- 'tests/**/test_*.py' 'tests/**/*_test.py'",
        "echo \"scripts/ci/not_run.py\"",
        "# python scripts/ci/commented_out.py",
        "cat scripts/ci/printed.py",
        "uv pip install --python .venv\\Scripts\\python.exe dist/x.whl",
        "uv sync --locked --python 3.12 --extra test",
    ])
    assert scripts_of(run) == []


def test_the_entry_point_is_judged_by_ast_at_module_level(tmp_path: Path) -> None:
    def write(name: str, body: str) -> Path:
        path = tmp_path / name
        path.write_text(body, encoding="utf-8")
        return path

    guarded = write("guarded.py", "def main():\n    return 0\n\n\nif __name__ == \"__main__\":\n    raise SystemExit(main())\n")
    reversed_ = write("reversed.py", "if \"__main__\" == __name__:\n    pass\n")
    no_guard = write("no_guard.py", "def main():\n    return 0\n")
    in_docstring = write("docstring.py", '"""if __name__ == \"__main__\":\n    pass\n"""\ndef main():\n    return 0\n')
    nested = write("nested.py", "def run():\n    if __name__ == \"__main__\":\n        pass\n")
    other_name = write("other.py", "if __name__ == \"something\":\n    pass\n")
    assert has_entry_point(guarded) and has_entry_point(reversed_)
    assert not has_entry_point(no_guard)
    assert not has_entry_point(in_docstring), "the text inside a docstring is not an entry point"
    assert not has_entry_point(nested), "an entry point inside a function never runs when the file is run"
    assert not has_entry_point(other_name)
