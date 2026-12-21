# Decisions (slice #1667, design group-share-incremental §2.2):
# - The key log is complete only while every change of an authoritative content
#   document happens inside ``BlockJournal.recording``.  The list names the
#   functions of the document package that apply an update or set a value; a
#   new one must be put inside ``recording`` (or shown not to touch an
#   authoritative content document) and then added here.
# - The two ``set`` functions are operations that only ``_run_stamped`` runs.
"""Every place that can change a content document is known."""

from __future__ import annotations

import ast
from pathlib import Path

from mobe.core.edge.adapters.storage.replicated_spaces import document

RECORDED = {
    ("coordinator/remote.py", "_accept_remote"),
    ("operations/content.py", "initialize"),
    ("operations/content.py", "content_operation"),
}
NOT_AUTHORITATIVE_CONTENT = {
    ("coordinator/registry.py", "__init__"),
    ("coordinator/registry.py", "load_directory"),
    ("model.py", "__init__"),
    ("model.py", "apply_update"),
    ("model.py", "update"),
}


def _sites() -> set[tuple[str, str]]:
    root = Path(document.__file__).parent
    found = set()
    for path in root.rglob("*.py"):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            nested = {
                id(node) for inner in ast.walk(function) if inner is not function and isinstance(inner, ast.FunctionDef)
                for node in ast.walk(inner)
            }
            for call in ast.walk(function):
                if id(call) in nested or not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
                    continue
                sets = call.func.attr == "set" and any(word.arg == "blocks" for word in call.keywords)
                if sets or call.func.attr == "apply_update":
                    found.add((path.relative_to(root).as_posix(), function.name))
    return found


def _recording() -> set[tuple[str, str]]:
    root = Path(document.__file__).parent
    return {
        (path.relative_to(root).as_posix(), function.name)
        for path in root.rglob("*.py")
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(function, ast.FunctionDef)
        and any(
            isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "recording"
            for call in ast.walk(function)
        )
    }


def test_the_two_places_that_change_a_content_document_record_it() -> None:
    assert _recording() == {("coordinator/commit.py", "_run_stamped"), ("coordinator/remote.py", "_accept_remote")}


def test_no_new_place_changes_a_document_unseen() -> None:
    assert _sites() == RECORDED | NOT_AUTHORITATIVE_CONTENT
